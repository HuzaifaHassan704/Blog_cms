from datetime import timedelta

from app.models import PostStatus
from app.utils import utcnow
from tests.conftest import make_category, make_post, make_tag


def test_only_live_posts_are_listed(client, db, admin):
    make_post(db, admin, "Live One")
    make_post(db, admin, "Draft One", status=PostStatus.DRAFT)
    make_post(db, admin, "Future One", status=PostStatus.SCHEDULED, publish_at=utcnow() + timedelta(days=1))
    page = client.get("/").text
    assert "Live One" in page
    assert "Draft One" not in page and "Future One" not in page


def test_draft_and_future_posts_return_404(client, db, admin):
    make_post(db, admin, "Draft One", status=PostStatus.DRAFT)
    make_post(db, admin, "Future One", status=PostStatus.PUBLISHED, publish_at=utcnow() + timedelta(days=1))
    assert client.get("/post/draft-one").status_code == 404
    assert client.get("/post/future-one").status_code == 404
    assert client.get("/post/missing").status_code == 404


def test_due_scheduled_post_is_public_before_the_worker_runs(client, db, admin):
    make_post(db, admin, "Due", status=PostStatus.SCHEDULED, publish_at=utcnow() - timedelta(seconds=5))
    assert client.get("/post/due").status_code == 200
    assert "Due" in client.get("/").text


def test_post_page_shows_author_category_and_tags(client, db, author):
    category = make_category(db, "News")
    tag = make_tag(db, "python")
    post = make_post(db, author, "Full Page", category_id=category.id)
    post.tags = [tag]
    db.commit()
    page = client.get("/post/full-page").text
    assert "Wendy Writer" in page and "I write things." in page
    assert "/category/news" in page and "/tag/python" in page
    assert "min read" in page


def test_category_tag_and_author_pages(client, db, author, other_author):
    category = make_category(db, "News")
    tag = make_tag(db, "python")
    a = make_post(db, author, "In News", category_id=category.id)
    a.tags = [tag]
    make_post(db, other_author, "Elsewhere")
    db.commit()
    assert "In News" in client.get("/category/news").text
    assert "Elsewhere" not in client.get("/category/news").text
    assert "In News" in client.get("/tag/python").text
    author_page = client.get("/author/writer").text
    assert "In News" in author_page and "Elsewhere" not in author_page and "Wendy Writer" in author_page
    for missing in ("/category/nope", "/tag/nope", "/author/nobody"):
        assert client.get(missing).status_code == 404


def test_inactive_author_page_is_gone(client, db, author):
    author.is_active = False
    db.commit()
    assert client.get("/author/writer").status_code == 404


def test_search_and_literal_wildcards(client, db, admin):
    make_post(db, admin, "Learning Python", body="<p>snakes</p>")
    make_post(db, admin, "Cooking pasta", body="<p>50% off</p>")
    found = client.get("/?q=python").text
    assert "Learning Python" in found and "Cooking pasta" not in found
    assert "Cooking pasta" in client.get("/?q=50%25").text
    nothing = client.get("/?q=%25").text  # '%' alone must not match everything
    assert "Learning Python" not in nothing
    assert "Nothing matched" in client.get("/?q=zzzz").text


def test_pagination(client, db, admin):
    for i in range(8):
        make_post(db, admin, f"Post {i}", publish_at=utcnow() - timedelta(hours=i + 1))
    first = client.get("/").text
    second = client.get("/?page=2").text
    assert "Post 0" in first and "Post 7" not in first and "Page 1 of 2" in first
    assert "Post 7" in second and "Post 0" not in second
    assert client.get("/?page=999").status_code == 200  # clamped to the last page
    assert client.get("/?page=-3").status_code == 200


def test_sidebar_counts_ignore_drafts(client, db, admin):
    category = make_category(db, "News")
    make_post(db, admin, "Live", category_id=category.id)
    make_post(db, admin, "Draft", status=PostStatus.DRAFT, category_id=category.id)
    page = client.get("/").text
    assert '<a href="/category/news">News</a> <span class="muted">1</span>' in page


def test_security_headers(client, admin_client):
    public = client.get("/")
    assert public.headers["x-content-type-options"] == "nosniff"
    assert public.headers["x-frame-options"] == "DENY"
    assert "script-src 'self'" in public.headers["content-security-policy"]
    assert admin_client.get("/admin").headers["cache-control"] == "no-store"


def test_custom_404_page(client):
    response = client.get("/nope")
    assert response.status_code == 404
    assert "Page not found" in response.text


def test_health_endpoints(client):
    assert client.get("/health/live").json() == {"status": "ok"}
    assert client.get("/health/ready").json() == {"status": "ok"}


def test_feed_autodiscovery_links(client):
    page = client.get("/").text
    assert 'href="/rss.xml"' in page and 'href="/atom.xml"' in page


def test_night_mode_toggle_is_on_public_and_admin_pages(client, admin_client):
    public = client.get("/").text
    assert 'id="theme-toggle"' in public
    assert "/static/theme.js" in public  # loaded early so a saved theme never flashes
    assert 'id="theme-toggle"' in admin_client.get("/admin").text


def test_theme_script_is_served_and_allowed_by_csp(client):
    response = client.get("/static/theme.js")
    assert response.status_code == 200
    assert "data-theme" in response.text
    # The page CSP only allows scripts from our own origin, so the toggle must not need inline scripts.
    csp = client.get("/").headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp


def test_page_transition_assets_are_served(client):
    css = client.get("/static/style.css").text
    assert "@view-transition" in css and "prefers-reduced-motion" in css
    js = client.get("/static/app.js").text
    assert "page-leaving" in js  # fallback leave animation
