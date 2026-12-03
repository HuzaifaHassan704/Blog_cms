"""Small helpers: time, slugs, pagination, safe redirects."""

import math
import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from email_validator import EmailNotValidError, validate_email
from fastapi import Request
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session


def utcnow() -> datetime:
    """Naive UTC 'now'. All datetimes in the database are naive UTC."""
    return datetime.now(UTC).replace(tzinfo=None)


def slugify(text: str, fallback: str = "post", max_len: int = 80) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:max_len].strip("-")
    return text or fallback


def unique_slug(db: Session, model: Any, base: str, exclude_id: int | None = None, max_len: int = 80) -> str:
    """Return `base`, or `base-2`, `base-3`... so that no other row of `model` uses it."""
    candidate = base
    n = 2
    while True:
        stmt = select(model.id).where(model.slug == candidate)
        if exclude_id is not None:
            stmt = stmt.where(model.id != exclude_id)
        if db.scalar(stmt) is None:
            return candidate
        suffix = f"-{n}"
        candidate = f"{base[: max_len - len(suffix)]}{suffix}"
        n += 1


def escape_like(value: str) -> str:
    """Escape LIKE wildcards so a search for '50%' matches literally (use escape='\\\\')."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def safe_next(value: str | None, default: str = "/admin") -> str:
    """Only allow same-site relative paths (prevents open redirects)."""
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return default
    if any(ord(c) < 32 for c in value):
        return default
    return value


@dataclass
class Page:
    number: int
    pages: int
    total: int
    per_page: int

    @property
    def has_prev(self) -> bool:
        return self.number > 1

    @property
    def has_next(self) -> bool:
        return self.number < self.pages

    @property
    def prev(self) -> int:
        return self.number - 1

    @property
    def next(self) -> int:
        return self.number + 1


def paginate(db: Session, stmt: Select, count_stmt: Select, page: int, per_page: int) -> tuple[list, Page]:
    """Run `stmt` for one page. `count_stmt` must be a `select(func.count(...))` with the same filters."""
    total = db.scalar(count_stmt) or 0
    pages = max(1, math.ceil(total / per_page))
    page = min(max(1, page), pages)
    items = db.scalars(stmt.limit(per_page).offset((page - 1) * per_page)).all()
    return list(items), Page(number=page, pages=pages, total=total, per_page=per_page)


def count_of(model_id_column, *conditions) -> Select:
    stmt = select(func.count(model_id_column))
    for condition in conditions:
        stmt = stmt.where(condition)
    return stmt


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def normalize_email(value: str | None) -> str | None:
    """Return the cleaned, lower-cased address, or None if it is not a valid e-mail address."""
    try:
        return validate_email((value or "").strip(), check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        return None


def parse_local_datetime(value: str | None, tz_offset: str | None) -> datetime | None:
    """Turn a browser 'datetime-local' value into naive UTC.

    `tz_offset` is JavaScript's `getTimezoneOffset()` (minutes, UTC minus local time),
    so UTC = local + offset. Without an offset the value is read as UTC.
    """
    value = (value or "").strip()
    if not value:
        return None
    for pattern in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            local = datetime.strptime(value, pattern)
            break
        except ValueError:
            continue
    else:
        return None
    try:
        offset = int(tz_offset or 0)
    except ValueError:
        offset = 0
    if abs(offset) > 14 * 60:
        offset = 0
    return local + timedelta(minutes=offset)
