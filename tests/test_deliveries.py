"""Subscriber e-mails are delivered per recipient and retried after temporary failures."""

import smtplib
from datetime import timedelta

import pytest
from sqlalchemy import select

import app.notifications as notifications
from app import mailer
from app.config import get_settings
from app.models import Delivery, DeliveryStatus, Post, PostStatus, Subscriber
from app.notifications import (
    notify_new_posts,
    queue_new_posts,
    requeue_failed,
    run_scheduled_tasks,
    send_due_deliveries,
)
from app.utils import utcnow
from tests.conftest import make_post, make_subscriber


@pytest.fixture
def retry_settings(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "email_max_attempts", 3)
    monkeypatch.setattr(settings, "email_retry_base_seconds", 300)
    return settings


def by_email(db):
    db.expire_all()
    result = {}
    for d in db.scalars(select(Delivery)):
        result[db.get(Subscriber, d.subscriber_id).email] = d
    return result


class FlakyMailbox:
    """Stands in for send_email: addresses in `down` raise like a failing SMTP server, the rest are delivered."""

    def __init__(self, monkeypatch, down=()):
        self.down = set(down)
        self.attempts = []
        self.delivered = []
        monkeypatch.setattr(notifications, "send_email", self)

    def __call__(self, to, subject, text, unsubscribe_url=None):
        self.attempts.append(to)
        if to in self.down:
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        self.delivered.append(to)
        return True


# ----------------------------------------------------------------------------- the requested behaviour


def test_failed_send_is_kept_and_retried_until_it_succeeds(db, admin, monkeypatch, retry_settings):
    make_subscriber(db, "good@example.com", token="g" * 24)
    make_subscriber(db, "flaky@example.com", token="f" * 24)
    mailbox = FlakyMailbox(monkeypatch, down={"flaky@example.com"})
    make_post(db, admin, "Big News")
    start = utcnow()

    # First run: one e-mail goes out, the other fails but is NOT forgotten.
    assert notify_new_posts(db, start) == 1
    rows = by_email(db)
    assert rows["good@example.com"].status == DeliveryStatus.SENT
    flaky = rows["flaky@example.com"]
    assert flaky.status == DeliveryStatus.PENDING
    assert flaky.attempts == 1
    assert "SMTPServerDisconnected" in flaky.last_error
    assert flaky.next_attempt_at == start + timedelta(seconds=300)
    assert db.scalar(select(Post.notified_at)) is not None  # the post counts as queued, yet the failure survives

    # The mail server comes back. The next scheduler run after the wait delivers the missing e-mail.
    mailbox.down.clear()
    assert notify_new_posts(db, start + timedelta(seconds=301)) == 1
    assert by_email(db)["flaky@example.com"].status == DeliveryStatus.SENT
    assert by_email(db)["flaky@example.com"].attempts == 2
    assert by_email(db)["flaky@example.com"].last_error == ""
    assert sorted(mailbox.delivered) == ["flaky@example.com", "good@example.com"]  # each exactly once

    # Nothing more is ever sent for this post.
    assert notify_new_posts(db, start + timedelta(days=1)) == 0
    assert len(mailbox.delivered) == 2


def test_successful_recipients_are_never_sent_a_duplicate_during_retries(db, admin, monkeypatch, retry_settings):
    make_subscriber(db, "good@example.com", token="g" * 24)
    make_subscriber(db, "flaky@example.com", token="f" * 24)
    mailbox = FlakyMailbox(monkeypatch, down={"flaky@example.com"})
    make_post(db, admin, "Once Only")
    start = utcnow()
    for minutes in (0, 6, 20, 60):  # keeps failing, keeps retrying
        notify_new_posts(db, start + timedelta(minutes=minutes))
    assert mailbox.delivered == ["good@example.com"]


def test_retries_wait_with_exponential_backoff_then_give_up(db, admin, monkeypatch, retry_settings):
    make_subscriber(db, "flaky@example.com", token="f" * 24)
    mailbox = FlakyMailbox(monkeypatch, down={"flaky@example.com"})
    make_post(db, admin, "Doomed")
    t0 = utcnow()

    notify_new_posts(db, t0)  # attempt 1 -> wait 300 s
    assert len(mailbox.attempts) == 1
    notify_new_posts(db, t0 + timedelta(seconds=299))  # too early: no new attempt
    assert len(mailbox.attempts) == 1

    t1 = t0 + timedelta(seconds=300)
    notify_new_posts(db, t1)  # attempt 2 -> wait 600 s
    assert len(mailbox.attempts) == 2
    assert by_email(db)["flaky@example.com"].next_attempt_at == t1 + timedelta(seconds=600)

    t2 = t1 + timedelta(seconds=600)
    notify_new_posts(db, t2)  # attempt 3 = the last one allowed
    assert len(mailbox.attempts) == 3
    failed = by_email(db)["flaky@example.com"]
    assert failed.status == DeliveryStatus.FAILED and failed.attempts == 3

    notify_new_posts(db, t2 + timedelta(days=7))  # failed for good: no more attempts
    assert len(mailbox.attempts) == 3


def test_administrator_can_requeue_failed_deliveries(db, admin, monkeypatch, retry_settings):
    make_subscriber(db, "flaky@example.com", token="f" * 24)
    mailbox = FlakyMailbox(monkeypatch, down={"flaky@example.com"})
    make_post(db, admin, "Second Chance")
    t = utcnow()
    for step in (0, 300, 900):
        notify_new_posts(db, t + timedelta(seconds=step))
    assert by_email(db)["flaky@example.com"].status == DeliveryStatus.FAILED

    mailbox.down.clear()
    assert requeue_failed(db, t + timedelta(hours=2)) == 1
    assert notify_new_posts(db, t + timedelta(hours=2)) == 1
    assert by_email(db)["flaky@example.com"].status == DeliveryStatus.SENT
    assert requeue_failed(db) == 0


def test_total_outage_loses_nothing(db, admin, monkeypatch, retry_settings):
    for name in ("a", "b", "c"):
        make_subscriber(db, f"{name}@example.com", token=name * 24)
    mailbox = FlakyMailbox(monkeypatch, down={"a@example.com", "b@example.com", "c@example.com"})
    make_post(db, admin, "Outage")
    t = utcnow()
    assert notify_new_posts(db, t) == 0
    assert {d.status for d in by_email(db).values()} == {DeliveryStatus.PENDING}
    mailbox.down.clear()
    assert notify_new_posts(db, t + timedelta(seconds=301)) == 3
    assert sorted(mailbox.delivered) == ["a@example.com", "b@example.com", "c@example.com"]


# ----------------------------------------------------------------------------- through the real SMTP code path


class FakeSMTP:
    """Replaces smtplib.SMTP so we exercise app.mailer.send_email itself."""

    online = False
    sent = []

    def __init__(self, host, port, timeout=None):
        if not FakeSMTP.online:
            raise smtplib.SMTPConnectError(421, b"Service not available")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        pass

    def send_message(self, message):
        FakeSMTP.sent.append((message["To"], message["Subject"], message["List-Unsubscribe"]))


def test_smtp_outage_then_recovery_end_to_end(db, admin, monkeypatch, retry_settings):
    settings = get_settings()
    monkeypatch.setattr(settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    FakeSMTP.online = False
    make_subscriber(db, "reader@example.com", token="r" * 24)
    make_post(db, admin, "Through SMTP")
    t = utcnow()

    run_scheduled_tasks(t)  # SMTP refuses the connection
    row = by_email(db)["reader@example.com"]
    assert row.status == DeliveryStatus.PENDING and "SMTPConnectError" in row.last_error
    assert FakeSMTP.sent == []

    FakeSMTP.online = True  # the provider is back
    run_scheduled_tasks(t + timedelta(minutes=10))
    assert by_email(db)["reader@example.com"].status == DeliveryStatus.SENT
    ((to, subject, list_unsubscribe),) = FakeSMTP.sent
    assert to == "reader@example.com" and subject == "New post: Through SMTP"
    assert list_unsubscribe.endswith("/unsubscribe/" + "r" * 24 + ">")


def test_publishing_through_the_admin_form_survives_an_smtp_outage(admin_client, db, monkeypatch, retry_settings):
    monkeypatch.setattr(get_settings(), "smtp_host", "smtp.test")
    monkeypatch.setattr(mailer.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent, FakeSMTP.online = [], False
    make_subscriber(db, "reader@example.com", token="r" * 24)
    response = admin_client.post(
        "/admin/posts/new",
        data={
            "title": "Live Post",
            "body": "<p>Hello subscribers</p>",
            "action": "publish",
            "csrf_token": admin_client.csrf,
        },
    )
    assert response.status_code == 303  # publishing itself is never blocked by mail trouble
    assert admin_client.get("/post/live-post").status_code == 200
    assert by_email(db)["reader@example.com"].status == DeliveryStatus.PENDING
    FakeSMTP.online = True
    run_scheduled_tasks(utcnow() + timedelta(minutes=10))
    assert [row[0] for row in FakeSMTP.sent] == ["reader@example.com"]


# ----------------------------------------------------------------------------- safety around the queue


def test_queueing_is_idempotent(db, admin):
    make_subscriber(db, "a@example.com", token="a" * 24)
    make_post(db, admin, "Queue Me")
    assert queue_new_posts(db) == 1
    assert queue_new_posts(db) == 0
    assert len(by_email(db)) == 1


def test_only_confirmed_subscribers_are_queued_and_late_subscribers_get_nothing_old(db, admin, monkeypatch):
    mailbox = FlakyMailbox(monkeypatch)
    make_subscriber(db, "yes@example.com", True, "y" * 24)
    make_subscriber(db, "pending@example.com", False, "p" * 24)
    make_post(db, admin, "Announcement")
    notify_new_posts(db)
    assert mailbox.delivered == ["yes@example.com"]
    make_subscriber(db, "late@example.com", True, "l" * 24)  # signs up afterwards
    notify_new_posts(db)
    assert mailbox.delivered == ["yes@example.com"]


def test_unsubscribing_cancels_pending_retries(db, admin, client, monkeypatch, retry_settings):
    make_subscriber(db, "leaving@example.com", token="x" * 24)
    mailbox = FlakyMailbox(monkeypatch, down={"leaving@example.com"})
    make_post(db, admin, "Goodbye")
    t = utcnow()
    notify_new_posts(db, t)
    assert by_email(db)["leaving@example.com"].status == DeliveryStatus.PENDING
    token = client.get("/").text.split('name="csrf_token" value="')[1].split('"')[0]
    client.post("/unsubscribe/" + "x" * 24, data={"csrf_token": token})
    mailbox.down.clear()
    assert notify_new_posts(db, t + timedelta(hours=1)) == 0
    assert mailbox.delivered == [] and by_email(db) == {}  # the delivery row went away with the subscriber


def test_unpublished_post_is_not_mailed_on_retry(db, admin, monkeypatch, retry_settings):
    make_subscriber(db, "a@example.com", token="a" * 24)
    mailbox = FlakyMailbox(monkeypatch, down={"a@example.com"})
    post = make_post(db, admin, "Pulled")
    t = utcnow()
    notify_new_posts(db, t)
    post.status = PostStatus.DRAFT  # the author changes their mind
    db.commit()
    mailbox.down.clear()
    assert notify_new_posts(db, t + timedelta(hours=1)) == 0
    assert by_email(db)["a@example.com"].status == DeliveryStatus.CANCELLED
    assert mailbox.delivered == []


def test_a_delivery_being_sent_is_not_picked_up_by_a_second_worker(db, admin, monkeypatch):
    make_subscriber(db, "a@example.com", token="a" * 24)
    make_post(db, admin, "Race")
    now = utcnow()
    queue_new_posts(db, now)
    delivered = []

    def slow_send(to, subject, text, unsubscribe_url=None):
        delivered.append(to)
        # while this e-mail is "in flight", another worker runs the same job at the same moment
        with notifications.SessionLocal() as other_db:
            assert send_due_deliveries(other_db, now) == 0

    monkeypatch.setattr(notifications, "send_email", slow_send)
    assert send_due_deliveries(db, now) == 1
    assert delivered == ["a@example.com"]  # sent once, not twice


def test_a_crashed_worker_does_not_strand_a_delivery(db, admin, monkeypatch):
    make_subscriber(db, "a@example.com", token="a" * 24)
    make_post(db, admin, "Crash")
    now = utcnow()
    queue_new_posts(db, now)
    # a worker leased the delivery and died: its lease is in the future, nobody else touches it ...
    row = db.scalar(select(Delivery))
    row.next_attempt_at = now + timedelta(seconds=notifications.LEASE_SECONDS)
    db.commit()
    mailbox = FlakyMailbox(monkeypatch)
    assert send_due_deliveries(db, now + timedelta(seconds=10)) == 0
    # ... but once the lease runs out it is sent
    assert send_due_deliveries(db, now + timedelta(seconds=notifications.LEASE_SECONDS + 1)) == 1
    assert mailbox.delivered == ["a@example.com"]


def test_batch_size_limits_one_run(db, admin, monkeypatch):
    monkeypatch.setattr(get_settings(), "email_batch_size", 2)
    for i in range(5):
        make_subscriber(db, f"s{i}@example.com", token=f"{i}" * 24)
    mailbox = FlakyMailbox(monkeypatch)
    make_post(db, admin, "Many")
    now = utcnow()
    assert notify_new_posts(db, now) == 2
    assert notify_new_posts(db, now) == 2
    assert notify_new_posts(db, now) == 1
    assert len(set(mailbox.delivered)) == 5


# ----------------------------------------------------------------------------- admin screen


def test_subscribers_page_reports_delivery_state_and_retries_failures(
    admin_client, db, admin, monkeypatch, retry_settings
):
    make_subscriber(db, "flaky@example.com", token="f" * 24)
    mailbox = FlakyMailbox(monkeypatch, down={"flaky@example.com"})
    make_post(db, admin, "Visible")
    t = utcnow()
    for step in (0, 300, 900):
        notify_new_posts(db, t + timedelta(seconds=step))
    page = admin_client.get("/admin/subscribers").text
    assert "1 failed for good" in page and "Retry the 1 failed e-mail" in page

    mailbox.down.clear()  # the problem is fixed, then the administrator presses the button
    response = admin_client.post("/admin/subscribers/retry-failed", data={"csrf_token": admin_client.csrf})
    assert response.status_code == 303
    assert by_email(db)["flaky@example.com"].status == DeliveryStatus.SENT  # re-queued and delivered right away
    assert mailbox.delivered == ["flaky@example.com"]
    assert "0 failed for good" in admin_client.get("/admin/subscribers").text


def test_retry_button_needs_csrf(admin_client):
    assert admin_client.post("/admin/subscribers/retry-failed").status_code == 403


def test_retry_button_is_admin_only(author_client):
    response = author_client.post("/admin/subscribers/retry-failed", data={"csrf_token": author_client.csrf})
    assert response.status_code == 403
