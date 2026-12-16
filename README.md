# Personal Blog with Full CMS

FastAPI · Jinja2 templates + HTML forms · SQLAlchemy 2.0 · Alembic · SQLite · CKEditor 5 · structlog · pytest · Docker · GitHub Actions

A server-rendered blog with a complete back office: write in a rich-text editor, keep drafts, publish or schedule,
organise with categories and tags, moderate comments, e-mail subscribers, and expose RSS/Atom feeds and a sitemap.

## Feature checklist

| Requirement | Where it lives |
|---|---|
| **Rich-text post editor (CKEditor)** | `app/templates/admin/post_form.html`, `app/static/editor.js` (CKEditor 5 from the CKEditor CDN, image upload to `/admin/upload`); saved HTML is sanitized with `nh3` (`app/security.py`) |
| **Draft / Publish / Schedule** | `app/routers/admin_posts.py` (`save_post`, `apply_status`); public visibility rule is `live_clause()` in `app/models.py`; `app/notifications.py` publishes due posts |
| **Categories, tags, author profiles** | `admin_taxonomy.py` (categories/tags), `admin_site.py` (users, profile page), public pages `/category/<slug>`, `/tag/<slug>`, `/author/<username>` |
| **Comments with moderation queue** | `public.py` (submit), `admin_comments.py` (approve / spam / delete, bulk actions); new comments are `pending` and invisible until approved |
| **E-mail subscription for new posts** | `subscribe.py` (double opt-in, unsubscribe page), `notifications.py` (one e-mail per post per confirmed subscriber), `mailer.py` |
| **RSS/Atom feed and sitemap** | `feeds.py`: `/rss.xml`, `/atom.xml`, `/sitemap.xml`, `/robots.txt` |

## Quick start

Requires Python 3.11+. From this folder:

```bash
python start.py --demo        # Windows: python start.py --demo   (or double-click start.bat)
```

The first run creates `.venv`, installs the packages, writes `.env` (random `SECRET_KEY`), creates the SQLite database and
the first administrator, adds sample posts (`--demo`, only on an empty blog) and opens http://127.0.0.1:8000/.

* Admin: http://127.0.0.1:8000/admin, username `admin`. There is **no default password**: on the first run `start.py`
  asks for the administrator's e-mail and password (typing is hidden; press Enter to have a random one-time password
  generated and shown once). For non-interactive runs set `ADMIN_EMAIL` and `ADMIN_PASSWORD` instead.
  Change the password later on *My profile*.
* `python start.py test` runs the test suite. Options: `--port 8001`, `--reload`, `--no-browser`.

Manual setup: `python -m venv .venv`, activate it, `pip install -r requirements-dev.txt`, copy `.env.example` to `.env`,
`alembic upgrade head`, `python -m scripts.create_admin you@example.com "Your Name" "<a strong password>"`,
`python -m scripts.seed_demo` (optional, needs an existing administrator), `uvicorn app.main:app --reload`.

> The editor loads CKEditor from `cdn.ckeditor.com`, so writing posts needs an internet connection. Without it the content
> box is a plain textarea (HTML still works and is sanitized). Everything else works offline.

## How the pieces work

**Roles.** *Administrator*: everything. *Author*: writes, edits, publishes and deletes **their own** posts, edits their own
profile. Other people's posts return 404 for authors. Moderation, categories, tags, users and subscribers are admin-only.

**Draft / Publish / Schedule.** A post has a `status` (`draft`, `scheduled`, `published`) and a UTC `publish_at`.
It is public only when status is *published* or *scheduled* **and** `publish_at` has passed, evaluated in the query itself,
so a post goes live on time even if the background worker is late. A scheduler loop (every 30 s, `SCHEDULER_INTERVAL_SECONDS`)
flips due *scheduled* posts to *published* and e-mails subscribers. The scheduling field is read in the author's own
time zone (the browser sends its UTC offset) and times in the admin are shown in local time.

**Subscriptions.** Visitors enter an address; a confirmation e-mail contains a link to a page with a *Confirm* button
(confirming on a plain GET would let mail scanners subscribe people). Every e-mail has an unsubscribe link and a
`List-Unsubscribe` header. Without `SMTP_HOST`, e-mails are only logged (and kept in `app.mailer.outbox`).

**Reliable, retryable delivery.** When a post goes live, one `Delivery` row is created per confirmed subscriber (in the same
transaction that marks the post as queued, so two workers cannot queue it twice). Each e-mail is then sent on its own:

* success: the row becomes `sent`;
* failure (SMTP down, timeout, rejected address): the row stays `pending` with a later `next_attempt_at`, and the
  scheduler (every 30 s) tries again with exponential backoff (5 min, 10 min, 20 min ... `EMAIL_RETRY_BASE_SECONDS`);
* after `EMAIL_MAX_ATTEMPTS` (default 5) failures the row becomes `failed`. The *Subscribers* page shows the counts and a
  **Retry failed e-mails** button;
* a failing address never blocks the others, nobody gets the same post twice, a delivery being sent is leased so two workers
  cannot send it at the same time (and a crashed worker's lease expires), and unsubscribing or unpublishing the post cancels
  pending retries. Publishing a post is never blocked by mail problems.

**Comments.** Name, e-mail (never shown) and text; a hidden honeypot field and a per-IP rate limit fight spam. Comments are
plain text (HTML is escaped). The moderation queue has Pending / Approved / Spam tabs and bulk actions. A comment written by
a signed-in administrator is approved automatically.

**Feeds.** RSS 2.0 and Atom list the 20 newest public posts with full content, absolute URLs (from `BASE_URL`) and tags as
categories. The sitemap lists the home page, every public post (with `lastmod`) and every category, tag and author page that has
public posts. Drafts and future posts never appear.

## Security notes

* Passwords: bcrypt, 8-72 bytes. Sessions are signed cookies (`HttpOnly`, `SameSite=Lax`, `Secure` in production); changing
  a password signs the account out everywhere else.
* **CSRF**: every POST needs a per-session token (forms and the image upload).
* **XSS**: editor HTML is sanitized with an allow-list on save *and* again on output; comments are escaped; public pages send
  `Content-Security-Policy: script-src 'self'`.
* Login throttling: 5 failures per IP + account name lock that pair for 15 minutes (a stranger cannot lock out the owner).
  Unknown and wrong accounts give the same message and take the same time.
* Uploads: PNG/JPEG/GIF/WebP only, type decided from the file content, random file names, 5 MB limit, `nosniff`. SVG is refused.
* Open redirects are blocked (`next` must be a local path). Spreadsheet formula injection is neutralised in the subscriber CSV.
* With `ENVIRONMENT=production` the app refuses to start unless `SECRET_KEY` is random and 32+ characters.
* Behind a reverse proxy start uvicorn with `--proxy-headers --forwarded-allow-ips=<proxy ip>`, otherwise every visitor
  shares the proxy's IP in the rate limits. The rate limiter is in memory (per worker).
* Not included on purpose: a Content-Security-Policy on the admin pages (the editor loads from a CDN).

## Database migrations (Alembic)

The schema is managed by Alembic (`alembic/versions/`). The app refuses to start on an empty database and tells you to
run the migrations; `python start.py` and the Docker image do it for you. Constraint names follow a naming convention
(`app/database.py`), so autogenerate and downgrades are deterministic.

```bash
alembic upgrade head                                   # apply all migrations
alembic downgrade -1                                   # roll back one
alembic revision --autogenerate -m "add something"     # after changing a model; REVIEW the generated file
alembic check                                          # fails if models and migrations differ
```

`tests/test_migrations.py` fails the build if a model changes without a migration, if upgrade/downgrade break, or if there
is more than one head. SQLite uses Alembic's batch mode automatically.

## Logging, request IDs, health checks

* Logs go through structlog: one JSON object per line in production, readable console output in development
  (`LOG_JSON`, `LOG_LEVEL`). Uvicorn's and the application's own log lines share the format.
* `RequestContextMiddleware` (pure ASGI) reads `X-Request-ID` (only if it is 8-128 characters of `[A-Za-z0-9._-]`, otherwise it
  makes one), returns it in the response header and puts it on every log line of that request. Each request writes one
  summary line (`method`, `path`, `status_code`, `duration_ms`, `client_ip`, `request_id`). The query string is never logged.
* `GET /health/live`: the process is up. `GET /health/ready`: the database answers (503 otherwise).

## Docker

The `Dockerfile` is multi-stage, runs as a non-root user (uid 10001), keeps the SQLite database and uploads in the `/data`
volume, applies migrations on start and has a `HEALTHCHECK` on `/health/ready`.

```bash
export SECRET_KEY=$(openssl rand -hex 32)          # PowerShell: $env:SECRET_KEY = python -c "import secrets;print(secrets.token_hex(32))"
docker compose up --build -d
docker compose run --rm blog python -m scripts.create_admin you@example.com "Your Name" "<a strong password>" yourname
```

Open http://localhost:8000/. `ENVIRONMENT=production` is set in the image, so cookies are `Secure` (serve it over HTTPS in
real deployments) and the app refuses a weak `SECRET_KEY`. Behind a reverse proxy set `FORWARDED_ALLOW_IPS` to the proxy's address.

## CI (GitHub Actions)

`.github/workflows/ci.yml` runs on pushes to `main` and on pull requests:
1. **lint:** `ruff check` and `ruff format --check`.
2. **test:** Python 3.12 and 3.13: `alembic upgrade head`, then `alembic check`, then `alembic downgrade base`, then
   `pytest --cov --cov-fail-under=90`.
3. **docker:** builds the image and checks that it runs as non-root and imports cleanly.

## Tests, lint, coverage

```bash
pytest                          # ~140 tests, in-memory SQLite, no services needed
pytest --cov --cov-report=term-missing
ruff check . && ruff format --check .
```

## Configuration

See `.env.example`: `SITE_NAME`, `SITE_TAGLINE`, `BASE_URL`, `POSTS_PER_PAGE`, `DATABASE_URL`, `SECRET_KEY`, `SMTP_*`,
`EMAIL_MAX_ATTEMPTS`, `EMAIL_RETRY_BASE_SECONDS`, `EMAIL_BATCH_SIZE`, `SCHEDULER_INTERVAL_SECONDS`, `UPLOAD_DIR`, `MAX_UPLOAD_MB`, `LOG_LEVEL`, `LOG_JSON`.

## Routes

Public: `/`, `/?q=`, `/post/<slug>`, `/category/<slug>`, `/tag/<slug>`, `/author/<username>`, `POST /post/<slug>/comment`,
`POST /subscribe`, `/subscribe/confirm/<token>`, `/unsubscribe/<token>`, `/rss.xml`, `/atom.xml`, `/sitemap.xml`, `/robots.txt`,
`/health/live`, `/health/ready`.

Admin (`/admin`): `login`, `posts` (list, `new`, `<id>/edit`, `<id>/preview`, `<id>/status`, `<id>/delete`), `comments`, `categories`,
`tags`, `users`, `subscribers` (+ `.csv`), `profile`, `upload`.

## Layout

```
app/        main.py config.py database.py models.py security.py deps.py web.py utils.py mailer.py notifications.py
            ratelimit.py logging_setup.py middleware.py   routers/ templates/ static/
alembic/    env.py + versions/ (migrations)
scripts/    create_admin.py  seed_demo.py
tests/      auth, posts, public, comments, subscribe, feeds, admin_misc, migrations, logging
Dockerfile  docker-compose.yml  .github/workflows/ci.yml  start.py  start.bat  requirements*.txt  pyproject.toml  .env.example
```
