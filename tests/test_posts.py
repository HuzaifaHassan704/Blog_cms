from datetime import timedelta

from sqlalchemy import select

from app import mailer
from app.models import Comment, Post, PostStatus, Tag
from app.notifications import publish_due_posts
from app.utils import utcnow
from tests.conftest import make_category, make_comment, make_post, make_subscriber, post_form_data


def submit(client, path="/admin/posts/new", **fields):
    return client.post(path, data=post_form_data(csrf_token=client.csrf, **fields))


def get_post(db, slug):
    db.expire_all()
    return db.scalar(select(Post).where(Post.slug == slug))


def test_save_draft_is_private(admin_client, db):
    response = submit(admin_client, title="Secret plans")
    assert response.status_code == 303
    assert response.headers["location"].endswith("/edit")
    post = get_post(db, "secret-plans")
    assert post.status == PostStatus.DRAFT
    assert admin_client.get("/post/secret-plans").status_code == 404
    assert "Secret plans" not in admin_client.get("/").text


def test_publish_makes_post_public_and_sets_date(admin_client, db):
    submit(admin_client, title="Big news", action="publish")
    post = get_post(db, "big-news")
    assert post.status == PostStatus.PUBLISHED
    assert abs(post.publish_at - utcnow()) < timedelta(seconds=30)
    assert "Hello there" in admin_client.get("/post/big-news").text


def test_publish_requires_content(admin_client, db):
    response = submit(admin_client, title="Empty", body="<p> </p>", action="publish")
    assert response.status_code == 422
    assert "Write some content" in response.text
    assert get_post(db, "empty") is None


def test_title_is_required_and_form_keeps_input(admin_client):
    response = submit(admin_client, title="  ", body="<p>keep me</p>")
    assert response.status_code == 422
    assert "Please give the post a title" in response.text
    assert "keep me" in response.text


def test_schedule_in_future_is_hidden_until_due(admin_client, db):
    when = (utcnow() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")
    response = submit(admin_client, title="Later", action="schedule", publish_at=when, tz_offset="0")
    assert response.status_code == 303
    post = get_post(db, "later")
    assert post.status == PostStatus.SCHEDULED
    assert admin_client.get("/post/later").status_code == 404
    # time passes ...
    post.publish_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert admin_client.get("/post/later").status_code == 200  # visible even before the worker runs
    assert publish_due_posts(db) == 1
    assert get_post(db, "later").status == PostStatus.PUBLISHED


def test_schedule_in_past_or_without_date_is_rejected(admin_client, db):
    past = (utcnow() - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M")
    assert "must be in the future" in submit(admin_client, title="P", action="schedule", publish_at=past).text
    assert "Choose a date" in submit(admin_client, title="P", action="schedule", publish_at="").text
    assert get_post(db, "p") is None


def test_schedule_converts_local_time_with_browser_offset(admin_client, db):
    # Karachi is UTC+5, so the browser reports getTimezoneOffset() = -300
    submit(admin_client, title="Karachi", action="schedule", publish_at="2099-01-01T10:00", tz_offset="-300")
    assert get_post(db, "karachi").publish_at.isoformat() == "2099-01-01T05:00:00"


def test_slugs_are_unique(admin_client, db):
    submit(admin_client, title="Same Title")
    submit(admin_client, title="Same Title")
    submit(admin_client, title="Same Title", slug="custom slug!")
    assert get_post(db, "same-title") and get_post(db, "same-title-2") and get_post(db, "custom-slug")


def test_editing_keeps_slug_and_original_publish_date(admin_client, db, admin):
    old = utcnow() - timedelta(days=30)
    post = make_post(db, admin, "Old Post", publish_at=old)
    response = submit(admin_client, f"/admin/posts/{post.id}/edit", title="Renamed", slug="old-post", action="publish")
    assert response.status_code == 303
    fresh = get_post(db, "old-post")
    assert fresh.title == "Renamed"
    assert fresh.publish_at == old


def test_unpublish_and_republish(admin_client, db, admin):
    post = make_post(db, admin, "Toggle")
    admin_client.post(f"/admin/posts/{post.id}/status", data={"action": "draft", "csrf_token": admin_client.csrf})
    assert admin_client.get("/post/toggle").status_code == 404
    admin_client.post(f"/admin/posts/{post.id}/status", data={"action": "publish", "csrf_token": admin_client.csrf})
    assert admin_client.get("/post/toggle").status_code == 200


def test_tags_and_category_are_saved(admin_client, db):
    category = make_category(db, "News")
    submit(admin_client, title="Tagged", tags="Python, web dev, python, ,FastAPI", category_id=str(category.id))
    post = get_post(db, "tagged")
    assert [t.name for t in post.tags] == ["FastAPI", "Python", "web dev"]
    assert post.category.name == "News"
    # editing with fewer tags removes the others but keeps the Tag rows
    submit(admin_client, f"/admin/posts/{post.id}/edit", title="Tagged", tags="Python")
    assert [t.name for t in get_post(db, "tagged").tags] == ["Python"]
    assert db.scalar(select(Tag).where(Tag.slug == "fastapi")) is not None


def test_unknown_category_and_too_many_tags_are_rejected(admin_client):
    assert "category does not exist" in submit(admin_client, title="x", category_id="999").text
    many = ",".join(f"t{i}" for i in range(11))
    assert "at most 10 tags" in submit(admin_client, title="x", tags=many).text


def test_editor_html_is_sanitized(admin_client, db):
    dirty = (
        '<p onclick="steal()">Hi <b>there</b></p><script>alert(1)</script>'
        '<a href="javascript:alert(2)">bad</a><a href="https://ok.example">good</a>'
        '<img src="/uploads/a.png" onerror="alert(3)"><iframe src="https://evil.example"></iframe>'
        '<figure class="image"><img src="/uploads/b.png"></figure>'
    )
    submit(admin_client, title="Dirty", body=dirty, action="publish")
    body = get_post(db, "dirty").body
    for forbidden in ("<script", "onclick", "onerror", "javascript:", "<iframe"):
        assert forbidden not in body
    assert "<b>there</b>" in body
    assert 'href="https://ok.example"' in body and "noopener" in body
    assert '<figure class="image">' in body
    page = admin_client.get("/post/dirty").text
    assert "alert(1)" not in page


def test_page_output_is_sanitized_even_if_database_was_tampered(client, db, admin):
    make_post(db, admin, "Tampered", body="<p>fine</p><script>alert(1)</script>")
    assert "<script>alert(1)" not in client.get("/post/tampered").text


def test_excerpt_is_generated_from_body(admin_client, db):
    submit(admin_client, title="Auto", body="<h2>Head</h2><p>First paragraph.</p><p>Second one.</p>", action="publish")
    assert "Head First paragraph. Second one." in admin_client.get("/").text


def test_authors_only_manage_their_own_posts(author_client, db, author, other_author, admin):
    mine = make_post(db, author, "Mine")
    theirs = make_post(db, other_author, "Theirs")
    assert author_client.get(f"/admin/posts/{mine.id}/edit").status_code == 200
    assert author_client.get(f"/admin/posts/{theirs.id}/edit").status_code == 404
    assert (
        author_client.post(f"/admin/posts/{theirs.id}/delete", data={"csrf_token": author_client.csrf}).status_code
        == 404
    )
    assert author_client.get(f"/admin/posts/{theirs.id}/preview").status_code == 404
    listing = author_client.get("/admin/posts").text
    assert "Mine" in listing and "Theirs" not in listing


def test_admin_can_edit_any_post_and_list_all(admin_client, db, author):
    post = make_post(db, author, "By Writer")
    assert admin_client.get(f"/admin/posts/{post.id}/edit").status_code == 200
    assert "By Writer" in admin_client.get("/admin/posts").text


def test_list_filters(admin_client, db, admin):
    make_post(db, admin, "Alpha Live")
    make_post(db, admin, "Beta Draft", status=PostStatus.DRAFT)
    only_drafts = admin_client.get("/admin/posts?status=draft").text
    assert "Beta Draft" in only_drafts and "Alpha Live" not in only_drafts
    found = admin_client.get("/admin/posts?q=alph").text
    assert "Alpha Live" in found and "Beta Draft" not in found


def test_delete_post_removes_its_comments(admin_client, db, admin):
    post = make_post(db, admin, "Doomed")
    post_id = post.id
    make_comment(db, post)
    response = admin_client.post(f"/admin/posts/{post_id}/delete", data={"csrf_token": admin_client.csrf})
    assert response.status_code == 303
    db.expire_all()
    assert db.scalar(select(Post).where(Post.id == post_id)) is None
    assert db.scalars(select(Comment)).all() == []


def test_post_forms_need_csrf(admin_client):
    assert admin_client.post("/admin/posts/new", data={"title": "x"}).status_code == 403


def test_preview_shows_draft_to_its_owner(admin_client, db, admin):
    draft = make_post(db, admin, "Preview me", status=PostStatus.DRAFT)
    response = admin_client.get(f"/admin/posts/{draft.id}/preview")
    assert response.status_code == 200
    assert "Preview" in response.text and "draft" in response.text


def test_anonymous_cannot_preview(client, db, admin):
    draft = make_post(db, admin, "Hidden", status=PostStatus.DRAFT)
    assert client.get(f"/admin/posts/{draft.id}/preview").status_code == 303


def test_publishing_emails_confirmed_subscribers_once(admin_client, db):
    make_subscriber(db, "yes@example.com", confirmed=True, token="a" * 24)
    make_subscriber(db, "no@example.com", confirmed=False, token="b" * 24)
    submit(admin_client, title="Announcement", action="publish")
    recipients = [m["to"] for m in mailer.outbox]
    assert recipients == ["yes@example.com"]
    assert "Announcement" in mailer.outbox[0]["subject"]
    # saving again does not announce the same post twice
    post = get_post(db, "announcement")
    submit(admin_client, f"/admin/posts/{post.id}/edit", title="Announcement", action="publish")
    assert len(mailer.outbox) == 1


def test_summary_separates_table_cells():
    from app.security import html_to_text

    assert html_to_text("<table><tr><th>Action</th><th>Result</th></tr><tr><td>A</td><td>B</td></tr></table>") == (
        "Action Result A B"
    )
