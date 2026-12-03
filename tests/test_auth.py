from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.models import Role
from tests.conftest import PASSWORD, csrf_from, login, make_user


def post_login(client, username, password, next_url="/admin"):
    token = csrf_from(client, "/admin/login")
    return client.post(
        "/admin/login", data={"username": username, "password": password, "next": next_url, "csrf_token": token}
    )


def test_login_success_and_dashboard(client, admin):
    response = post_login(client, "admin", PASSWORD)
    assert response.status_code == 303
    assert response.headers["location"] == "/admin"
    dashboard = client.get("/admin")
    assert dashboard.status_code == 200
    assert "Ada Admin" in dashboard.text


def test_login_with_email_is_case_insensitive(client, admin):
    assert post_login(client, "ADMIN@Example.com", PASSWORD).status_code == 303


def test_wrong_password_and_unknown_user_look_identical(client, admin):
    wrong = post_login(client, "admin", "nope-nope-nope")
    unknown = post_login(client, "ghost", "nope-nope-nope")
    assert wrong.status_code == unknown.status_code == 401
    assert "Incorrect username or password." in wrong.text
    assert "Incorrect username or password." in unknown.text


def test_inactive_user_cannot_log_in(client, db):
    make_user(db, "gone", Role.AUTHOR, is_active=False)
    assert post_login(client, "gone", PASSWORD).status_code == 401


def test_login_requires_csrf_token(client, admin):
    response = client.post("/admin/login", data={"username": "admin", "password": PASSWORD})
    assert response.status_code == 403


def test_anonymous_is_redirected_to_login_with_next(client):
    response = client.get("/admin/posts?status=draft")
    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/login?next=/admin/posts")


def test_next_parameter_cannot_redirect_off_site(client, admin):
    for bad in ("https://evil.example", "//evil.example", "/\\evil.example"):
        client.cookies.clear()
        response = post_login(client, "admin", PASSWORD, next_url=bad)
        assert response.headers["location"] == "/admin"


def test_next_parameter_is_followed_for_local_paths(client, admin):
    response = post_login(client, "admin", PASSWORD, next_url="/admin/posts")
    assert response.headers["location"] == "/admin/posts"


def test_logout_ends_session_and_needs_csrf(admin_client):
    assert admin_client.post("/admin/logout").status_code == 403
    assert admin_client.post("/admin/logout", data={"csrf_token": admin_client.csrf}).status_code == 303
    assert admin_client.get("/admin").status_code == 303


def test_login_throttle_is_per_account_and_blocks_correct_password(client, admin, db):
    make_user(db, "other", Role.AUTHOR)
    get_settings().rate_limit_enabled = True
    for _ in range(5):
        assert post_login(client, "admin", "wrong-wrong-1").status_code == 401
    blocked = post_login(client, "admin", PASSWORD)
    assert blocked.status_code == 429
    assert "Too many failed attempts" in blocked.text
    # a different account (a different key) is not locked out by someone guessing 'admin'
    assert post_login(client, "other", PASSWORD).status_code == 303


def test_password_change_signs_out_other_sessions(client, admin):
    first = TestClient(app, follow_redirects=False)
    login(first, "admin")
    csrf = login(client, "admin")
    response = client.post(
        "/admin/profile/password",
        data={"current_password": PASSWORD, "new_password": "BrandNewPass99", "csrf_token": csrf},
    )
    assert response.status_code == 303
    assert client.get("/admin").status_code == 200  # this session stays valid
    assert first.get("/admin").status_code == 303  # the other one does not


def test_password_change_rejects_wrong_current_and_weak_new(admin_client):
    bad_current = admin_client.post(
        "/admin/profile/password",
        data={"current_password": "wrong", "new_password": "BrandNewPass99", "csrf_token": admin_client.csrf},
    )
    assert bad_current.status_code == 422
    weak = admin_client.post(
        "/admin/profile/password",
        data={"current_password": PASSWORD, "new_password": "short", "csrf_token": admin_client.csrf},
    )
    assert weak.status_code == 422
    assert "at least 8 characters" in weak.text


def test_author_cannot_open_admin_only_pages(author_client):
    for path in ("/admin/users", "/admin/comments", "/admin/categories", "/admin/tags", "/admin/subscribers"):
        assert author_client.get(path).status_code == 403, path
