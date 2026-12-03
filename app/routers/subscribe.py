"""E-mail subscription with double opt-in and one-click-page unsubscribe."""

import logging
import secrets

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.mailer import send_email
from app.models import Subscriber
from app.ratelimit import limiter
from app.security import verify_csrf
from app.utils import client_ip, normalize_email, safe_next, utcnow
from app.web import flash, public_render

router = APIRouter()
logger = logging.getLogger("blog.subscribe")


def _send_confirmation(address: str, token: str) -> None:
    settings = get_settings()
    link = f"{settings.base_url.rstrip('/')}/subscribe/confirm/{token}"
    try:
        send_email(
            address,
            f"Confirm your subscription to {settings.site_name}",
            f"Someone (hopefully you) asked to get new posts from {settings.site_name} by e-mail.\n\n"
            f"Confirm here: {link}\n\nIf this was not you, just ignore this message.\n",
        )
    except Exception:
        logger.exception("Could not send the confirmation e-mail")


@router.post("/subscribe", dependencies=[Depends(verify_csrf)])
def subscribe(
    request: Request,
    background: BackgroundTasks,
    email: str = Form(""),
    website: str = Form(""),  # honeypot
    next: str = Form("/"),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    target = safe_next(next, "/")
    thanks = "Almost done! If that address can receive mail, we sent you a link to confirm."

    if website.strip():
        flash(request, thanks, "success")
        return RedirectResponse(target, status_code=303)

    address = normalize_email(email)
    if not address:
        flash(request, "Please enter a valid e-mail address.", "error")
        return RedirectResponse(target, status_code=303)
    if not limiter.allow(f"subscribe:{client_ip(request)}", settings.subscribe_rate_limit, 3600):
        flash(request, "Too many sign-up attempts. Please try again later.", "error")
        return RedirectResponse(target, status_code=303)

    subscriber = db.scalar(select(Subscriber).where(Subscriber.email == address))
    if subscriber is None:
        subscriber = Subscriber(email=address, token=secrets.token_urlsafe(32))
        db.add(subscriber)
        db.commit()
    if not subscriber.confirmed:
        background.add_task(_send_confirmation, address, subscriber.token)
    # Same answer whether or not the address was already subscribed: nothing is revealed.
    flash(request, thanks, "success")
    return RedirectResponse(target, status_code=303)


def _get_subscriber(db: Session, token: str) -> Subscriber | None:
    return db.scalar(select(Subscriber).where(Subscriber.token == token))


@router.get("/subscribe/confirm/{token}")
def confirm_page(token: str, request: Request, db: Session = Depends(get_db)):
    """Shows a button instead of confirming on GET, so mail scanners cannot subscribe people."""
    subscriber = _get_subscriber(db, token)
    return public_render(
        request, db, "subscription.html",
        {"mode": "confirm", "valid": subscriber is not None, "token": token},
        status_code=200 if subscriber else 404,
    )  # fmt: skip


@router.post("/subscribe/confirm/{token}", dependencies=[Depends(verify_csrf)])
def confirm(token: str, request: Request, db: Session = Depends(get_db)):
    subscriber = _get_subscriber(db, token)
    if subscriber is None:
        raise HTTPException(404, "This confirmation link is not valid.")
    if not subscriber.confirmed:
        subscriber.confirmed = True
        subscriber.confirmed_at = utcnow()
        db.commit()
    flash(request, "You are subscribed. Thank you!", "success")
    return RedirectResponse("/", status_code=303)


@router.get("/unsubscribe/{token}")
def unsubscribe_page(token: str, request: Request, db: Session = Depends(get_db)):
    subscriber = _get_subscriber(db, token)
    return public_render(
        request, db, "subscription.html",
        {"mode": "unsubscribe", "valid": subscriber is not None, "token": token},
        status_code=200 if subscriber else 404,
    )  # fmt: skip


@router.post("/unsubscribe/{token}", dependencies=[Depends(verify_csrf)])
def unsubscribe(token: str, request: Request, db: Session = Depends(get_db)):
    subscriber = _get_subscriber(db, token)
    if subscriber is None:
        raise HTTPException(404, "This unsubscribe link is not valid.")
    db.delete(subscriber)
    db.commit()
    flash(request, "You have been unsubscribed. We will not e-mail you again.", "success")
    return RedirectResponse("/", status_code=303)
