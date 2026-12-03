import os
import re
import tempfile

# Settings are read when the app is imported, so configure the test environment first.
os.environ.update(
    ENVIRONMENT="test",
    DATABASE_URL="sqlite://",  # one shared in-memory database
    SECRET_KEY="test-secret-key-test-secret-key-1234",
    SCHEDULER_ENABLED="false",
    RATE_LIMIT_ENABLED="false",
    BCRYPT_ROUNDS="4",
    UPLOAD_DIR=tempfile.mkdtemp(prefix="blog-test-uploads-"),
    BASE_URL="https://blog.test",
    SITE_NAME="Test Blog",
)

from datetime import timedelta  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import mailer  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Category, Comment, CommentStatus, Post, PostStatus, Role, Subscriber, Tag, User  # noqa: E402
from app.ratelimit import limiter  # noqa: E402
from app.security import hash_password  # noqa: E402
from app.utils import utcnow  # noqa: E402

PASSWORD = "CorrectHorse42"


@pytest.fixture(autouse=True)
def fresh_state():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    limiter.clear()
    mailer.outbox.clear()
    settings = get_settings()
    settings.rate_limit_enabled = False
    yield
    settings.rate_limit_enabled = False


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def client():
    with TestClient(app, follow_redirects=False) as c:
        yield c


def make_user(db, username="admin", role=Role.ADMIN, **extra):
    user = User(
        username=username,
        email=extra.pop("email", f"{username}@example.com"),
        display_name=extra.pop("display_name", username.title()),
        password_hash=hash_password(PASSWORD),
        role=role,
        **extra,
    )
    db.add(user)
    db.commit()
    return user


@pytest.fixture
def admin(db):
    return make_user(db, "admin", Role.ADMIN, display_name="Ada Admin")


@pytest.fixture
def author(db):
    return make_user(db, "writer", Role.AUTHOR, display_name="Wendy Writer", bio="I write things.")


@pytest.fixture
def other_author(db):
    return make_user(db, "other", Role.AUTHOR, display_name="Otto Other")


def make_post(
    db, author, title="Hello World", status=PostStatus.PUBLISHED, publish_at=None, body="<p>Body text</p>", **extra
):
    if publish_at is None and status != PostStatus.DRAFT:
        publish_at = utcnow() - timedelta(hours=1)
    slug = extra.pop("slug", title.lower().replace(" ", "-"))
    post = Post(title=title, slug=slug, body=body, status=status, publish_at=publish_at, author_id=author.id, **extra)
    db.add(post)
    db.commit()
    return post


def make_comment(db, post, status=CommentStatus.PENDING, name="Visitor", body="Nice post!"):
    comment = Comment(post_id=post.id, name=name, email="v@example.com", body=body, status=status)
    db.add(comment)
    db.commit()
    return comment


def make_category(db, name="News"):
    category = Category(name=name, slug=name.lower())
    db.add(category)
    db.commit()
    return category


def make_tag(db, name="python"):
    tag = Tag(name=name, slug=name.lower())
    db.add(tag)
    db.commit()
    return tag


def make_subscriber(db, email="fan@example.com", confirmed=True, token="tok-" + "x" * 20):
    sub = Subscriber(email=email, token=token, confirmed=confirmed)
    db.add(sub)
    db.commit()
    return sub


CSRF_META = re.compile(r'<meta name="csrf-token" content="([^"]+)"')
CSRF_INPUT = re.compile(r'name="csrf_token" value="([^"]+)"')


def csrf_from(client, path="/admin/login"):
    """Fetch a page and return the CSRF token of the current session."""
    html = client.get(path).text
    match = CSRF_META.search(html) or CSRF_INPUT.search(html)
    assert match, f"no CSRF token on {path}"
    return match.group(1)


def login(client, username="admin", password=PASSWORD):
    token = csrf_from(client, "/admin/login")
    response = client.post("/admin/login", data={"username": username, "password": password, "csrf_token": token})
    assert response.status_code == 303, response.text
    return csrf_from(client, "/admin")  # the session (and token) changes on login


@pytest.fixture
def admin_client(client, admin):
    client.csrf = login(client, "admin")
    return client


@pytest.fixture
def author_client(client, author):
    client.csrf = login(client, "writer")
    return client


def post_form_data(**overrides):
    data = {
        "title": "My first post",
        "body": "<p>Hello there, this is a post.</p>",
        "action": "draft",
        "csrf_token": "",
    }
    data.update(overrides)
    return data
