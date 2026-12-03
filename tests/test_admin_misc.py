import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import Category, Post, PostStatus, Role, Tag, User
from tests.conftest import PASSWORD, csrf_from, login, make_comment, make_post, make_tag

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def test_dashboard_counts(admin_client, db, admin):
    make_post(db, admin, "A")
    make_post(db, admin, "B", status=PostStatus.DRAFT)
    make_comment(db, make_post(db, admin, "C"))
    page = admin_client.get("/admin").text
    assert "Published" in page and "Comments to review" in page
    assert '<div class="n">2</div>Published' in page
    assert '<div class="n">1</div>Drafts' in page
    assert '<div class="n">1</div>Comments to review' in page


def test_author_dashboard_only_counts_own_posts(author_client, db, author, other_author):
    make_post(db, author, "Mine")
    make_post(db, other_author, "Theirs")
    assert '<div class="n">1</div>Published' in author_client.get("/admin").text


# ----------------------------------------------------------------- taxonomy


def test_category_crud(admin_client, db, admin):
    token = admin_client.csrf
    admin_client.post(
        "/admin/categories", data={"name": "  Travel  Tips ", "description": "Trips", "csrf_token": token}
    )
    category = db.scalar(select(Category))
    assert (category.name, category.slug) == ("Travel Tips", "travel-tips")
    duplicate = admin_client.post("/admin/categories", data={"name": "travel tips", "csrf_token": token})
    assert duplicate.status_code == 303
    assert len(db.scalars(select(Category)).all()) == 1
    admin_client.post(
        f"/admin/categories/{category.id}", data={"name": "Trips", "description": "x", "csrf_token": token}
    )
    db.expire_all()
    assert db.get(Category, category.id).name == "Trips"
    post = make_post(db, admin, "In category", category_id=category.id)
    admin_client.post(f"/admin/categories/{category.id}/delete", data={"csrf_token": token})
    db.expire_all()
    assert db.scalar(select(Category)) is None
    assert db.get(Post, post.id).category_id is None  # the post survives


def test_tag_rename_and_delete(admin_client, db, admin):
    tag = make_tag(db, "python")
    tag_id = tag.id
    make_tag(db, "web")
    token = admin_client.csrf
    assert "python" in admin_client.get("/admin/tags").text
    admin_client.post(f"/admin/tags/{tag.id}", data={"name": "Python 3", "csrf_token": token})
    db.expire_all()
    assert db.get(Tag, tag.id).slug == "python-3"
    clash = admin_client.post(f"/admin/tags/{tag.id}", data={"name": "WEB", "csrf_token": token})
    assert clash.status_code == 303
    db.expire_all()
    assert db.get(Tag, tag.id).name == "Python 3"
    admin_client.post(f"/admin/tags/{tag_id}/delete", data={"csrf_token": token})
    db.expire_all()
    assert db.get(Tag, tag_id) is None


def test_taxonomy_needs_csrf(admin_client):
    assert admin_client.post("/admin/categories", data={"name": "x"}).status_code == 403


# ----------------------------------------------------------------- users


def new_user(client, **fields):
    data = {
        "username": "newbie", "email": "newbie@example.com", "display_name": "New Bie",
        "role": "author", "password": "Passw0rd!long", "csrf_token": client.csrf,
    }  # fmt: skip
    data.update(fields)
    return client.post("/admin/users/new", data=data)


def test_create_user_and_login_as_them(admin_client, db):
    assert new_user(admin_client).status_code == 303
    user = db.scalar(select(User).where(User.username == "newbie"))
    assert user.role == Role.AUTHOR and user.password_hash.startswith("$2")
    fresh = admin_client.__class__(admin_client.app, follow_redirects=False)
    login(fresh, "newbie", "Passw0rd!long")
    assert fresh.get("/admin").status_code == 200


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"username": "A B"}, "Username"),
        ({"username": "admin"}, "taken"),
        ({"email": "nope"}, "valid e-mail"),
        ({"email": "admin@example.com"}, "already used"),
        ({"password": "short"}, "at least 8"),
        ({"password": "x" * 80}, "too long"),
        ({"role": "root"}, "Choose a role"),
        ({"display_name": " "}, "display name"),
    ],
)
def test_user_validation(admin_client, admin, overrides, message):
    response = new_user(admin_client, **overrides)
    assert response.status_code == 422
    assert message in response.text


def test_edit_user_role_and_status(admin_client, db, author):
    token = admin_client.csrf
    response = admin_client.post(
        f"/admin/users/{author.id}",
        data={
            "email": author.email,
            "display_name": "Promoted",
            "role": "admin",
            "is_active": "on",
            "csrf_token": token,
        },
    )
    assert response.status_code == 303
    db.expire_all()
    assert (db.get(User, author.id).role, db.get(User, author.id).display_name) == ("admin", "Promoted")


def test_deactivated_user_loses_access(admin_client, db, author):
    other = admin_client.__class__(admin_client.app, follow_redirects=False)
    login(other, "writer")
    assert other.get("/admin").status_code == 200
    admin_client.post(
        f"/admin/users/{author.id}",
        data={
            "email": author.email,
            "display_name": "W",
            "role": "author",
            "csrf_token": admin_client.csrf,
        },  # no is_active
    )
    assert other.get("/admin").status_code == 303  # existing session is dead too
    assert "Incorrect" in (
        other.post(
            "/admin/login", data={"username": "writer", "password": PASSWORD, "csrf_token": csrf_from(other)}
        ).text
    )


def test_last_admin_cannot_be_demoted_or_deactivated(admin_client, db, admin):
    base = {"email": admin.email, "display_name": "Ada", "csrf_token": admin_client.csrf}
    demote = admin_client.post(f"/admin/users/{admin.id}", data={**base, "role": "author", "is_active": "on"})
    deactivate = admin_client.post(f"/admin/users/{admin.id}", data={**base, "role": "admin"})
    for response in (demote, deactivate):
        assert response.status_code == 422
        assert "last active administrator" in response.text
    db.expire_all()
    assert db.get(User, admin.id).role == "admin" and db.get(User, admin.id).is_active


def test_admin_password_reset_signs_user_out(admin_client, db, author):
    other = admin_client.__class__(admin_client.app, follow_redirects=False)
    login(other, "writer")
    admin_client.post(
        f"/admin/users/{author.id}",
        data={
            "email": author.email,
            "display_name": "W",
            "role": "author",
            "is_active": "on",
            "password": "ResetPass123",
            "csrf_token": admin_client.csrf,
        },
    )
    assert other.get("/admin").status_code == 303
    login(other, "writer", "ResetPass123")


def test_profile_update_and_avatar_validation(author_client, db, author):
    ok = author_client.post(
        "/admin/profile",
        data={
            "display_name": "Wendy W",
            "email": "wendy@example.com",
            "bio": "Hello",
            "avatar_url": "https://img.example/me.png",
            "csrf_token": author_client.csrf,
        },
    )
    assert ok.status_code == 303
    db.expire_all()
    assert db.get(User, author.id).display_name == "Wendy W"
    bad = author_client.post(
        "/admin/profile",
        data={
            "display_name": "W",
            "email": "w@example.com",
            "avatar_url": "javascript:alert(1)",
            "csrf_token": author_client.csrf,
        },
    )
    assert bad.status_code == 422
    taken = author_client.post(
        "/admin/profile", data={"display_name": "W", "email": "wendy@example.com", "csrf_token": author_client.csrf}
    )
    assert taken.status_code == 303  # own address is fine


def test_profile_email_must_be_unique(author_client, admin):
    response = author_client.post(
        "/admin/profile", data={"display_name": "W", "email": admin.email, "csrf_token": author_client.csrf}
    )
    assert response.status_code == 422 and "already used" in response.text


# ----------------------------------------------------------------- uploads


def upload(client, content, name="pic.png", token=True):
    headers = {"X-CSRF-Token": client.csrf} if token else {}
    return client.post("/admin/upload", files={"upload": (name, content, "image/png")}, headers=headers)


def test_upload_png_is_stored_and_served(admin_client):
    response = upload(admin_client, PNG)
    assert response.status_code == 200
    url = response.json()["url"]
    assert url.startswith("/uploads/") and url.endswith(".png")
    served = admin_client.get(url)
    assert served.status_code == 200 and served.content == PNG
    assert served.headers["x-content-type-options"] == "nosniff"


def test_upload_type_is_detected_from_content_not_filename(admin_client):
    assert upload(admin_client, b"<script>alert(1)</script>", "evil.png").status_code == 415
    assert upload(admin_client, b'<svg xmlns="http://www.w3.org/2000/svg"/>', "x.svg").status_code == 415
    renamed = upload(admin_client, b"\xff\xd8\xff\xe0" + b"0" * 20, "photo.php")
    assert renamed.status_code == 200 and renamed.json()["url"].endswith(".jpg")  # extension comes from the content


def test_upload_size_limit(admin_client):
    too_big = PNG + b"0" * (get_settings().max_upload_mb * 1024 * 1024)
    response = upload(admin_client, too_big)
    assert response.status_code == 413
    assert "larger than" in response.json()["error"]["message"]


def test_upload_requires_csrf_and_login(admin_client, client):
    assert upload(admin_client, PNG, token=False).status_code == 403
    anonymous = admin_client.__class__(admin_client.app, follow_redirects=False)
    response = anonymous.post(
        "/admin/upload", files={"upload": ("a.png", PNG, "image/png")}, headers={"X-CSRF-Token": "whatever"}
    )
    assert response.status_code == 403  # no session, so the token cannot match


def test_upload_requires_login_even_with_matching_token(client, admin):
    token = csrf_from(client, "/admin/login")
    response = client.post(
        "/admin/upload", files={"upload": ("a.png", PNG, "image/png")}, headers={"X-CSRF-Token": token}
    )
    assert response.status_code == 401
    assert "sign in" in response.json()["error"]["message"].lower()


# ----------------------------------------------------------------- configuration


def test_production_refuses_a_weak_secret(monkeypatch):
    from app.main import create_app

    settings = get_settings()
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "secret_key", "dev-secret-change-me")
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app()


def test_helpers():
    from app.utils import parse_local_datetime, safe_next, slugify

    assert slugify("Héllo, Wörld! 2026") == "hello-world-2026"
    assert slugify("日本語") == "post"
    assert safe_next("/admin/posts") == "/admin/posts"
    assert safe_next("http://x.example") == "/admin"
    assert parse_local_datetime("2030-05-01T10:00", "-300").isoformat() == "2030-05-01T05:00:00"
    assert parse_local_datetime("garbage", "0") is None
    assert (
        parse_local_datetime("2030-05-01T10:00", "99999").isoformat() == "2030-05-01T10:00:00"
    )  # absurd offset ignored
