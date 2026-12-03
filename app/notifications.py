"""Publishing scheduled posts and e-mailing subscribers about new posts."""

import logging
from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.mailer import send_email
from app.models import Post, PostStatus, Subscriber, live_clause
from app.security import html_to_text
from app.utils import utcnow

logger = logging.getLogger("blog.notify")


def publish_due_posts(db: Session, now: datetime | None = None) -> int:
    """Flip 'scheduled' posts whose time has come to 'published'."""
    now = now or utcnow()
    result = db.execute(
        update(Post)
        .where(
            Post.status == PostStatus.SCHEDULED,
            Post.publish_at.is_not(None),
            Post.publish_at <= now,
        )
        .values(status=PostStatus.PUBLISHED)
    )
    db.commit()
    return result.rowcount or 0


def post_url(post: Post) -> str:
    return f"{get_settings().base_url.rstrip('/')}/post/{post.slug}"


def unsubscribe_url(subscriber: Subscriber) -> str:
    return f"{get_settings().base_url.rstrip('/')}/unsubscribe/{subscriber.token}"


def notify_new_posts(db: Session, now: datetime | None = None) -> int:
    """E-mail confirmed subscribers about every live post not announced yet. Returns e-mails sent."""
    now = now or utcnow()
    settings = get_settings()
    candidates = db.scalars(
        select(Post).where(live_clause(now), Post.notified_at.is_(None)).order_by(Post.publish_at)
    ).all()
    sent = 0
    for post in candidates:
        # Claim the post first, so two workers (or the scheduler and a request) never both send it.
        claimed = db.execute(
            update(Post).where(Post.id == post.id, Post.notified_at.is_(None)).values(notified_at=now)
        ).rowcount
        db.commit()
        if not claimed:
            continue
        subscribers = db.scalars(select(Subscriber).where(Subscriber.confirmed.is_(True))).all()
        summary = post.excerpt or html_to_text(post.body)[:300]
        for subscriber in subscribers:
            text = (
                f"{post.title}\n\n{summary}\n\nRead it here: {post_url(post)}\n\n"
                f"-- {settings.site_name}\n"
                f"Unsubscribe: {unsubscribe_url(subscriber)}\n"
            )
            try:
                send_email(
                    subscriber.email,
                    f"New post: {post.title}",
                    text,
                    unsubscribe_url=unsubscribe_url(subscriber),
                )
                sent += 1
            except Exception:  # one bad address or SMTP hiccup must not stop the others
                logger.exception("Could not e-mail subscriber %s about post %s", subscriber.id, post.id)
    return sent


def run_scheduled_tasks() -> None:
    """Publish due posts and notify subscribers. Called by the scheduler and after publishing."""
    with SessionLocal() as db:
        publish_due_posts(db)
        notify_new_posts(db)
