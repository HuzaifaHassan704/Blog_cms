from sqlalchemy import select

from app.config import get_settings
from app.models import Comment, CommentStatus, PostStatus
from tests.conftest import csrf_from, make_comment, make_post


def comment(client, slug, **fields):
    data = {
        "name": "Sam",
        "email": "sam@example.com",
        "body": "Great article!",
        "csrf_token": csrf_from(client, f"/post/{slug}"),
    }
    data.update(fields)
    return client.post(f"/post/{slug}/comment", data=data)


def stored(db):
    db.expire_all()
    return db.scalars(select(Comment)).all()


def test_new_comment_is_pending_and_not_shown(client, db, admin):
    make_post(db, admin, "Talk")
    response = comment(client, "talk")
    assert response.status_code == 303
    assert response.headers["location"] == "/post/talk#comments"
    assert [c.status for c in stored(db)] == [CommentStatus.PENDING]
    page = client.get("/post/talk").text
    assert "Great article!" not in page
    assert "waiting for moderation" in page  # the flash message


def test_approved_comments_show_without_email_and_spam_stays_hidden(client, db, admin):
    post = make_post(db, admin, "Talk")
    make_comment(db, post, CommentStatus.APPROVED, "Alice", "Visible one")
    make_comment(db, post, CommentStatus.PENDING, "Bob", "Pending one")
    make_comment(db, post, CommentStatus.SPAM, "Eve", "Buy pills")
    page = client.get("/post/talk").text
    assert "Visible one" in page and "1 comment<" in page
    assert "Pending one" not in page and "Buy pills" not in page
    assert "v@example.com" not in page


def test_comment_html_is_escaped(client, db, admin):
    post = make_post(db, admin, "Talk")
    make_comment(db, post, CommentStatus.APPROVED, "<b>Mallory</b>", "<script>alert(1)</script>")
    page = client.get("/post/talk").text
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "<b>Mallory</b>" not in page


def test_honeypot_stores_nothing(client, db, admin):
    make_post(db, admin, "Talk")
    response = comment(client, "talk", website="http://spam.example")
    assert response.status_code == 303
    assert stored(db) == []


def test_validation_errors_keep_input(client, db, admin):
    make_post(db, admin, "Talk")
    response = comment(client, "talk", name="", email="not-an-email", body="x" * 2001)
    assert response.status_code == 422
    for message in ("enter your name", "valid e-mail", "at most 2000"):
        assert message in response.text
    assert stored(db) == []
    kept = comment(client, "talk", email="bad", body="Keep this text")
    assert "Keep this text" in kept.text


def test_comment_needs_csrf_token(client, db, admin):
    make_post(db, admin, "Talk")
    response = client.post("/post/talk/comment", data={"name": "a", "email": "a@example.com", "body": "hello"})
    assert response.status_code == 403
    assert stored(db) == []


def test_cannot_comment_on_draft_or_missing_post(client, db, admin):
    make_post(db, admin, "Hidden", status=PostStatus.DRAFT)
    token = csrf_from(client, "/")
    data = {"name": "a", "email": "a@example.com", "body": "hello", "csrf_token": token}
    assert client.post("/post/hidden/comment", data=data).status_code == 404
    assert client.post("/post/missing/comment", data=data).status_code == 404


def test_comment_rate_limit(client, db, admin):
    make_post(db, admin, "Talk")
    get_settings().rate_limit_enabled = True
    codes = [comment(client, "talk", body=f"Comment number {i}").status_code for i in range(7)]
    assert codes[:5] == [303] * 5
    assert codes[5:] == [429, 429]
    assert len(stored(db)) == 5


def test_admin_comments_are_published_immediately(admin_client, db, admin):
    make_post(db, admin, "Talk")
    admin_client.post(
        "/post/talk/comment",
        data={"name": "Ada", "email": "a@example.com", "body": "Owner here", "csrf_token": admin_client.csrf},
    )
    assert stored(db)[0].status == CommentStatus.APPROVED


def test_moderation_queue_approve_spam_delete(admin_client, db, admin):
    post = make_post(db, admin, "Talk")
    one = make_comment(db, post, body="First")
    two = make_comment(db, post, body="Second")
    three = make_comment(db, post, body="Third")
    ids = (one.id, two.id, three.id)
    queue = admin_client.get("/admin/comments").text
    assert "First" in queue and "Pending (3)" in queue

    def act(comment_id, action):
        return admin_client.post(
            f"/admin/comments/{comment_id}/{action}", data={"csrf_token": admin_client.csrf, "next": "/admin/comments"}
        )

    assert act(ids[0], "approve").status_code == 303
    assert act(ids[1], "spam").status_code == 303
    assert act(ids[2], "delete").status_code == 303
    db.expire_all()
    by_id = {c.id: c.status for c in db.scalars(select(Comment))}
    assert by_id == {ids[0]: CommentStatus.APPROVED, ids[1]: CommentStatus.SPAM}
    assert "First" in admin_client.get("/post/talk").text
    assert act(999, "approve").status_code == 404
    assert act(ids[0], "explode").status_code == 404


def test_bulk_actions(admin_client, db, admin):
    post = make_post(db, admin, "Talk")
    comments = [make_comment(db, post, body=f"C{i}") for i in range(3)]
    ids = [c.id for c in comments]
    approve = admin_client.post(
        "/admin/comments/bulk", data={"action": "approve", "ids": ids[:2], "csrf_token": admin_client.csrf}
    )
    assert approve.status_code == 303
    db.expire_all()
    assert sorted(c.status for c in db.scalars(select(Comment))) == ["approved", "approved", "pending"]
    admin_client.post("/admin/comments/bulk", data={"action": "delete", "ids": ids, "csrf_token": admin_client.csrf})
    assert stored(db) == []
    nothing = admin_client.post("/admin/comments/bulk", data={"action": "approve", "csrf_token": admin_client.csrf})
    assert nothing.status_code == 303  # friendly message, no crash


def test_moderation_is_admin_only(author_client, client, db, admin):
    post = make_post(db, admin, "Talk")
    pending = make_comment(db, post)
    response = author_client.post(f"/admin/comments/{pending.id}/approve", data={"csrf_token": author_client.csrf})
    assert response.status_code == 403
    assert author_client.get("/admin/comments").status_code == 403


def test_open_redirect_in_moderation_is_blocked(admin_client, db, admin):
    pending = make_comment(db, make_post(db, admin, "Talk"))
    response = admin_client.post(
        f"/admin/comments/{pending.id}/approve",
        data={"csrf_token": admin_client.csrf, "next": "https://evil.example"},
    )
    assert response.headers["location"] == "/admin/comments"
