from sqlalchemy import select

from app import mailer
from app.config import get_settings
from app.models import PostStatus, Subscriber
from app.notifications import notify_new_posts, run_scheduled_tasks
from tests.conftest import csrf_from, make_post, make_subscriber


def subscribe(client, email="reader@example.com", **fields):
    data = {"email": email, "next": "/", "csrf_token": csrf_from(client, "/")}
    data.update(fields)
    return client.post("/subscribe", data=data)


def subscribers(db):
    db.expire_all()
    return db.scalars(select(Subscriber)).all()


def test_double_opt_in_flow(client, db):
    response = subscribe(client)
    assert response.status_code == 303
    (sub,) = subscribers(db)
    assert sub.confirmed is False
    assert len(mailer.outbox) == 1
    assert f"https://blog.test/subscribe/confirm/{sub.token}" in mailer.outbox[0]["text"]

    page = client.get(f"/subscribe/confirm/{sub.token}")  # a mail scanner opening the link ...
    assert page.status_code == 200
    assert subscribers(db)[0].confirmed is False  # ... must not subscribe anyone

    confirm = client.post(f"/subscribe/confirm/{sub.token}", data={"csrf_token": csrf_from(client, "/")})
    assert confirm.status_code == 303
    assert subscribers(db)[0].confirmed is True
    assert subscribers(db)[0].confirmed_at is not None


def test_same_answer_for_new_and_existing_addresses(client, db):
    make_subscriber(db, "reader@example.com", confirmed=True)
    first = subscribe(client, "reader@example.com")
    second = subscribe(client, "someone-new@example.com")
    assert first.status_code == second.status_code == 303
    assert len(subscribers(db)) == 2
    assert [m["to"] for m in mailer.outbox] == ["someone-new@example.com"]  # no mail to an already confirmed address
    assert "If that address can receive mail" in client.get("/").text


def test_resubscribing_does_not_duplicate(client, db):
    subscribe(client)
    subscribe(client)
    subscribe(client, "READER@Example.com")
    assert len(subscribers(db)) == 1


def test_invalid_email_and_honeypot(client, db):
    assert subscribe(client, "nope").status_code == 303
    assert subscribers(db) == []
    assert "valid e-mail" in client.get("/").text
    subscribe(client, "bot@example.com", website="http://spam.example")
    assert subscribers(db) == []


def test_subscribe_needs_csrf_and_safe_redirect(client, db):
    assert client.post("/subscribe", data={"email": "a@example.com"}).status_code == 403
    response = subscribe(client, next="https://evil.example")
    assert response.headers["location"] == "/"


def test_subscribe_rate_limit(client, db):
    get_settings().rate_limit_enabled = True
    for i in range(5):
        subscribe(client, f"user{i}@example.com")
    subscribe(client, "user6@example.com")
    assert len(subscribers(db)) == 5
    assert "Too many sign-up attempts" in client.get("/").text


def test_only_confirmed_subscribers_get_each_new_post_once(db, admin):
    make_subscriber(db, "yes@example.com", True, "t" * 24)
    make_subscriber(db, "no@example.com", False, "u" * 24)
    make_post(db, admin, "Fresh News")
    assert notify_new_posts(db) == 1
    (mail,) = mailer.outbox
    assert mail["to"] == "yes@example.com"
    assert mail["subject"] == "New post: Fresh News"
    assert "https://blog.test/post/fresh-news" in mail["text"]
    assert "https://blog.test/unsubscribe/" + "t" * 24 in mail["text"]
    assert notify_new_posts(db) == 0  # never twice


def test_drafts_and_future_posts_send_nothing(db, admin):
    from datetime import timedelta

    from app.utils import utcnow

    make_subscriber(db)
    make_post(db, admin, "Draft", status=PostStatus.DRAFT)
    make_post(db, admin, "Later", status=PostStatus.SCHEDULED, publish_at=utcnow() + timedelta(days=1))
    run_scheduled_tasks()
    assert len(mailer.outbox) == 0


def test_scheduled_post_is_published_and_announced_when_due(db, admin):
    from datetime import timedelta

    from app.models import Post
    from app.utils import utcnow

    make_subscriber(db)
    post = make_post(db, admin, "Timed", status=PostStatus.SCHEDULED, publish_at=utcnow() + timedelta(hours=1))
    run_scheduled_tasks()
    assert len(mailer.outbox) == 0
    post.publish_at = utcnow() - timedelta(seconds=1)  # the hour passes
    db.commit()
    run_scheduled_tasks()
    db.expire_all()
    assert db.get(Post, post.id).status == PostStatus.PUBLISHED
    assert [m["subject"] for m in mailer.outbox] == ["New post: Timed"]
    run_scheduled_tasks()
    assert len(mailer.outbox) == 1


def test_unsubscribe_flow(client, db):
    make_subscriber(db, token="z" * 24)
    page = client.get("/unsubscribe/" + "z" * 24)
    assert page.status_code == 200 and "Unsubscribe me" in page.text
    assert len(subscribers(db)) == 1  # a GET alone changes nothing
    response = client.post("/unsubscribe/" + "z" * 24, data={"csrf_token": csrf_from(client, "/")})
    assert response.status_code == 303
    assert subscribers(db) == []
    assert client.get("/unsubscribe/" + "z" * 24).status_code == 404


def test_one_failing_address_does_not_stop_the_rest(db, admin, monkeypatch):
    import app.notifications as notifications

    make_subscriber(db, "bad@example.com", True, "b" * 24)
    make_subscriber(db, "good@example.com", True, "g" * 24)
    real_send = notifications.send_email

    def flaky(to, *args, **kwargs):
        if to == "bad@example.com":
            raise RuntimeError("mailbox full")
        return real_send(to, *args, **kwargs)

    monkeypatch.setattr(notifications, "send_email", flaky)
    make_post(db, admin, "Resilient")
    assert notify_new_posts(db) == 1
    assert [m["to"] for m in mailer.outbox] == ["good@example.com"]


def test_admin_subscriber_list_csv_and_delete(admin_client, db):
    make_subscriber(db, "+plus@example.com", True, "p" * 24)
    sub = make_subscriber(db, "other@example.com", False, "q" * 24)
    page = admin_client.get("/admin/subscribers").text
    assert "+plus@example.com" in page and "waiting for confirmation" in page
    csv_text = admin_client.get("/admin/subscribers.csv").text
    assert "'+plus@example.com" in csv_text  # spreadsheet formula injection is neutralised
    admin_client.post(f"/admin/subscribers/{sub.id}/delete", data={"csrf_token": admin_client.csrf})
    assert [s.email for s in subscribers(db)] == ["+plus@example.com"]


def test_subscriber_pages_are_admin_only(author_client):
    assert author_client.get("/admin/subscribers").status_code == 403
    assert author_client.get("/admin/subscribers.csv").status_code == 403
