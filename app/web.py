"""Template engine, flash messages and the helpers that build page contexts."""

from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Category, Comment, CommentStatus, Post, Tag, User, live_clause, post_tags
from app.security import get_csrf_token, sanitize_html
from app.utils import utcnow

BASE_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


def flash(request: Request, message: str, category: str = "info") -> None:
    messages = request.session.get("_flash", [])
    messages.append([category, message])
    request.session["_flash"] = messages


def get_flashed(request: Request) -> list:
    return request.session.pop("_flash", [])


def _fmt_date(value: datetime | None, pattern: str = "%b %d, %Y") -> str:
    return value.strftime(pattern) if value else ""


def _iso(value: datetime | None) -> str:
    """ISO 8601 with a Z suffix (our datetimes are naive UTC); the browser script localises it."""
    return value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if value else ""


def _input_dt(value: datetime | None) -> str:
    return value.strftime("%Y-%m-%dT%H:%M") if value else ""


templates.env.globals.update(
    settings=get_settings(),
    csrf_token=get_csrf_token,
    get_flashed=get_flashed,
    quote=quote,
    now=utcnow,
)
templates.env.filters["date"] = _fmt_date
templates.env.filters["iso"] = _iso
templates.env.filters["input_dt"] = _input_dt
templates.env.filters["clean_html"] = sanitize_html  # defence in depth: sanitized on save *and* on output


def render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    return templates.TemplateResponse(request, name, context or {}, status_code=status_code)


def sidebar_context(db: Session) -> dict:
    """Categories and popular tags (with counts of public posts) for the public sidebar."""
    now = utcnow()
    categories = db.execute(
        select(Category, func.count(Post.id))
        .join(Post, Post.category_id == Category.id)
        .where(live_clause(now))
        .group_by(Category.id)
        .order_by(Category.name)
    ).all()
    tags = db.execute(
        select(Tag, func.count(Post.id).label("n"))
        .join(post_tags, post_tags.c.tag_id == Tag.id)
        .join(Post, Post.id == post_tags.c.post_id)
        .where(live_clause(now))
        .group_by(Tag.id)
        .order_by(func.count(Post.id).desc(), Tag.name)
        .limit(20)
    ).all()
    return {"side_categories": categories, "side_tags": tags}


def public_render(request: Request, db: Session, name: str, context: dict | None = None, status_code: int = 200):
    ctx = {**sidebar_context(db), **(context or {})}
    return render(request, name, ctx, status_code)


def admin_render(
    request: Request,
    db: Session,
    user: User,
    name: str,
    context: dict | None = None,
    status_code: int = 200,
):
    pending = 0
    if user.is_admin:
        pending = db.scalar(select(func.count(Comment.id)).where(Comment.status == CommentStatus.PENDING))
    ctx = {"user": user, "pending_count": pending, **(context or {})}
    return render(request, name, ctx, status_code)
