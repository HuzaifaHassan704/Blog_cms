"""Publishing scheduled posts and e-mailing subscribers about new posts.

Delivery is per recipient and retryable:

1. **Queue**: when a post goes live, every confirmed subscriber gets a `Delivery` row (once, atomically).
2. **Send**: due deliveries are sent one by one. Success marks the row `sent`. A failure (SMTP down, bad
   address, timeout) keeps it `pending` with a later `next_attempt_at` (exponential backoff), so the next
   scheduler run tries again. After `EMAIL_MAX_ATTEMPTS` failures it becomes `failed` and an administrator can
   re-queue it from the Subscribers page.

A failure for one subscriber never affects the others, and nobody receives the same post twice.
"""

import logging
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import SessionLocal
from app.mailer import send_email
from app.models import Delivery, DeliveryStatus, Post, PostStatus, Subscriber, live_clause
from app.security import html_to_text
from app.utils import utcnow

logger = logging.getLogger("blog.notify")

# While one worker is sending a delivery it is "leased" for this long. Nobody else picks it up in that time;
# if the worker dies mid-send, the lease runs out and the delivery is tried again.
LEASE_SECONDS = 300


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


def queue_new_posts(db: Session, now: datetime | None = None) -> int:
    """Create a pending delivery for every confirmed subscriber of every live post not queued yet.

    `posts.notified_at` records when a post was queued. Claiming the post and creating its deliveries happen in
    one transaction, so a crash cannot leave a post marked as queued without deliveries, and two workers
    cannot queue the same post twice. Returns the number of deliveries created.
    """
    now = now or utcnow()
    posts = db.scalars(select(Post).where(live_clause(now), Post.notified_at.is_(None)).order_by(Post.publish_at)).all()
    queued = 0
    for post in posts:
        claimed = db.execute(
            update(Post).where(Post.id == post.id, Post.notified_at.is_(None)).values(notified_at=now)
        ).rowcount
        if not claimed:  # another worker got there first
            db.rollback()
            continue
        subscriber_ids = db.scalars(select(Subscriber.id).where(Subscriber.confirmed.is_(True))).all()
        db.add_all(
            Delivery(post_id=post.id, subscriber_id=sid, next_attempt_at=now, created_at=now) for sid in subscriber_ids
        )
        db.commit()
        queued += len(subscriber_ids)
    return queued


def _compose(post: Post, subscriber: Subscriber) -> tuple[str, str]:
    settings = get_settings()
    summary = post.excerpt or html_to_text(post.body)[:300]
    text = (
        f"{post.title}\n\n{summary}\n\nRead it here: {post_url(post)}\n\n"
        f"-- {settings.site_name}\n"
        f"Unsubscribe: {unsubscribe_url(subscriber)}\n"
    )
    return f"New post: {post.title}", text


def send_due_deliveries(db: Session, now: datetime | None = None) -> int:
    """Send every pending delivery that is due (first attempts and retries). Returns e-mails sent."""
    now = now or utcnow()
    settings = get_settings()
    due_ids = db.scalars(
        select(Delivery.id)
        .where(Delivery.status == DeliveryStatus.PENDING, Delivery.next_attempt_at <= now)
        .order_by(Delivery.next_attempt_at, Delivery.id)
        .limit(settings.email_batch_size)
    ).all()

    sent = 0
    for delivery_id in due_ids:
        # Lease the delivery so no other worker sends it while we are busy with it.
        leased = db.execute(
            update(Delivery)
            .where(
                Delivery.id == delivery_id,
                Delivery.status == DeliveryStatus.PENDING,
                Delivery.next_attempt_at <= now,
            )
            .values(next_attempt_at=now + timedelta(seconds=LEASE_SECONDS))
        ).rowcount
        db.commit()
        if not leased:
            continue

        delivery = db.get(Delivery, delivery_id)
        if delivery is None:  # the subscriber unsubscribed in the meantime
            continue
        post = db.get(Post, delivery.post_id)
        subscriber = db.get(Subscriber, delivery.subscriber_id)
        if post is None or subscriber is None or not subscriber.confirmed or not post.is_live(now):
            delivery.status = DeliveryStatus.CANCELLED
            db.commit()
            continue

        subject, text = _compose(post, subscriber)
        try:
            send_email(subscriber.email, subject, text, unsubscribe_url=unsubscribe_url(subscriber))
        except Exception as exc:  # SMTP down, timeout, rejected address ...: keep it and try again later
            delivery.attempts += 1
            delivery.last_error = f"{type(exc).__name__}: {exc}"[:300]
            if delivery.attempts >= settings.email_max_attempts:
                delivery.status = DeliveryStatus.FAILED
                logger.error(
                    "E-mail delivery %s gave up after %s attempts (%s)",
                    delivery.id,
                    delivery.attempts,
                    type(exc).__name__,
                )
            else:
                wait = settings.email_retry_base_seconds * 2 ** (delivery.attempts - 1)
                delivery.next_attempt_at = now + timedelta(seconds=wait)
                logger.warning(
                    "E-mail delivery %s failed (attempt %s, %s); retrying in %s s",
                    delivery.id, delivery.attempts, type(exc).__name__, wait,
                )  # fmt: skip
        else:
            delivery.status = DeliveryStatus.SENT
            delivery.attempts += 1
            delivery.last_error = ""
            delivery.sent_at = now
            sent += 1
        db.commit()
    return sent


def requeue_failed(db: Session, now: datetime | None = None) -> int:
    """Give up-for-good deliveries a fresh set of attempts (administrator action)."""
    now = now or utcnow()
    result = db.execute(
        update(Delivery)
        .where(Delivery.status == DeliveryStatus.FAILED)
        .values(status=DeliveryStatus.PENDING, attempts=0, next_attempt_at=now)
    )
    db.commit()
    return result.rowcount or 0


def notify_new_posts(db: Session, now: datetime | None = None) -> int:
    """Queue announcements for new posts, then send everything that is due. Returns e-mails sent."""
    now = now or utcnow()
    queue_new_posts(db, now)
    return send_due_deliveries(db, now)


def run_scheduled_tasks(now: datetime | None = None) -> None:
    """Publish due posts, announce them and retry failed e-mails. Run by the scheduler and after publishing."""
    with SessionLocal() as db:
        publish_due_posts(db, now)
        notify_new_posts(db, now)
