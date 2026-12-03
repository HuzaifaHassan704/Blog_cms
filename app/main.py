"""Application factory."""

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import inspect, text
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

from app.config import DEFAULT_SECRET, get_settings
from app.database import engine
from app.deps import LoginRequired
from app.logging_setup import configure_logging
from app.middleware import RequestContextMiddleware
from app.notifications import run_scheduled_tasks
from app.routers import admin_comments, admin_posts, admin_site, admin_taxonomy, auth, feeds, public, subscribe
from app.web import BASE_DIR, render

logger = logging.getLogger("blog")

PUBLIC_CSP = (
    "default-src 'self'; img-src 'self' https: data:; style-src 'self'; script-src 'self'; "
    "frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
)


async def scheduler_loop(interval: int) -> None:
    """Every `interval` seconds: publish scheduled posts that are due and e-mail subscribers."""
    while True:
        try:
            await asyncio.to_thread(run_scheduled_tasks)
        except Exception:
            logger.exception("Scheduled task run failed")
        await asyncio.sleep(interval)


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings)
    if settings.is_production and (settings.secret_key == DEFAULT_SECRET or len(settings.secret_key) < 32):
        raise RuntimeError("Set SECRET_KEY to a random value of 32+ characters when ENVIRONMENT=production.")

    upload_dir = Path(settings.upload_dir)
    upload_dir.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if not inspect(engine).has_table("posts"):
            raise RuntimeError("The database is not set up. Run:  alembic upgrade head")
        task = None
        if settings.scheduler_enabled:
            task = asyncio.create_task(scheduler_loop(settings.scheduler_interval_seconds))
        yield
        if task:
            task.cancel()

    app = FastAPI(title=settings.site_name, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.secret_key,
        session_cookie="blog_session",
        same_site="lax",
        https_only=settings.is_production,
        max_age=settings.session_max_age_days * 86400,
    )

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        if request.url.path.startswith("/admin"):
            headers.setdefault("Cache-Control", "no-store")  # the admin editor loads CKEditor from a CDN
        else:
            headers.setdefault("Content-Security-Policy", PUBLIC_CSP)
        if settings.is_production:
            headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @app.exception_handler(LoginRequired)
    async def login_required(request: Request, exc: LoginRequired):
        if request.headers.get("x-csrf-token"):  # a script (the image upload), not a page
            return JSONResponse({"error": {"message": "Please sign in again."}}, status_code=401)
        return RedirectResponse(f"/admin/login?next={quote(exc.next_url, safe='/')}", status_code=303)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path == "/admin/upload":
            return JSONResponse({"error": {"message": str(exc.detail)}}, status_code=exc.status_code)
        titles = {403: "Not allowed", 404: "Page not found", 405: "Not allowed", 429: "Slow down"}
        return render(
            request, "error.html",
            {
                "code": exc.status_code,
                "title": titles.get(exc.status_code, "Something went wrong"),
                "message": exc.detail,
            },
            exc.status_code,
        )  # fmt: skip

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, _exc: RequestValidationError):
        return render(
            request, "error.html",
            {"code": 422, "title": "Invalid request", "message": "The request could not be understood."}, 422,
        )  # fmt: skip

    @app.get("/health/live", include_in_schema=False)
    def health_live():
        """The process is up."""
        return {"status": "ok"}

    @app.get("/health/ready", include_in_schema=False)
    def health_ready():
        """The database answers (503 otherwise); used by Docker and load balancers."""
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except Exception:
            logger.exception("Readiness check failed")
            return JSONResponse({"status": "database unavailable"}, status_code=503)
        return {"status": "ok"}

    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
    app.mount("/uploads", StaticFiles(directory=str(upload_dir)), name="uploads")

    app.add_middleware(RequestContextMiddleware)  # added last = outermost: it sees every response

    for module in (auth, admin_site, admin_posts, admin_taxonomy, admin_comments, subscribe, feeds, public):
        app.include_router(module.router)
    return app


app = create_app()
