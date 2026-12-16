"""Dashboard, profiles, user management, subscribers and image uploads."""

import csv
import io
import re
import secrets
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from app.config import get_settings
from app.database import get_db
from app.deps import require_admin, require_user
from app.models import Comment, CommentStatus, Delivery, Post, PostStatus, Role, Subscriber, User
from app.notifications import requeue_failed, run_scheduled_tasks
from app.security import hash_password, password_fingerprint, validate_password, verify_csrf, verify_password
from app.utils import normalize_email, paginate
from app.web import admin_render, flash

router = APIRouter(prefix="/admin")

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,39}$")


# ------------------------------------------------------------------ dashboard


@router.get("")
def dashboard(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    mine = [] if user.is_admin else [Post.author_id == user.id]
    by_status = dict(db.execute(select(Post.status, func.count(Post.id)).where(*mine).group_by(Post.status)).all())
    recent = db.scalars(
        select(Post).options(joinedload(Post.author)).where(*mine).order_by(Post.updated_at.desc()).limit(6)
    ).all()
    ctx = {
        "counts": {s: by_status.get(s, 0) for s in PostStatus.ALL},
        "recent": recent,
        "pending_comments": [],
        "subscriber_count": 0,
    }
    if user.is_admin:
        ctx["pending_comments"] = db.scalars(
            select(Comment)
            .options(joinedload(Comment.post))
            .where(Comment.status == CommentStatus.PENDING)
            .order_by(Comment.created_at.desc())
            .limit(5)
        ).all()
        ctx["subscriber_count"] = db.scalar(select(func.count(Subscriber.id)).where(Subscriber.confirmed.is_(True)))
    return admin_render(request, db, user, "admin/dashboard.html", ctx)


# ------------------------------------------------------------------ own profile


def _valid_avatar(url: str) -> bool:
    return not url or url.startswith(("https://", "http://", "/uploads/"))


@router.get("/profile")
def profile_form(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    return admin_render(request, db, user, "admin/profile.html", {"errors": []})


@router.post("/profile", dependencies=[Depends(verify_csrf)])
def update_profile(
    request: Request,
    display_name: str = Form(""),
    email: str = Form(""),
    bio: str = Form(""),
    avatar_url: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    errors = []
    name = " ".join(display_name.split())
    clean_email = normalize_email(email)
    avatar_url = avatar_url.strip()
    if not name or len(name) > 80:
        errors.append("Enter a display name (80 characters at most).")
    if not clean_email:
        errors.append("Enter a valid e-mail address.")
    elif clean_email != user.email and db.scalar(select(User.id).where(User.email == clean_email)):
        errors.append("That e-mail address is already used.")
    if len(bio) > 1000:
        errors.append("The bio can be at most 1000 characters.")
    if not _valid_avatar(avatar_url) or len(avatar_url) > 500:
        errors.append("The picture must be an http(s) link or an uploaded /uploads/ file.")
    if errors:
        return admin_render(request, db, user, "admin/profile.html", {"errors": errors}, status_code=422)
    user.display_name, user.email, user.bio, user.avatar_url = name, clean_email, bio.strip(), avatar_url
    db.commit()
    flash(request, "Profile saved.", "success")
    return RedirectResponse("/admin/profile", status_code=303)


@router.post("/profile/password", dependencies=[Depends(verify_csrf)])
def change_password(
    request: Request,
    current_password: str = Form(""),
    new_password: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    problem = None
    if not verify_password(current_password, user.password_hash):
        problem = "Your current password is not correct."
    else:
        problem = validate_password(new_password)
    if problem:
        return admin_render(request, db, user, "admin/profile.html", {"errors": [problem]}, status_code=422)
    user.password_hash = hash_password(new_password)
    db.commit()
    request.session["pv"] = password_fingerprint(user.password_hash)  # stay signed in here, sign out elsewhere
    flash(request, "Password changed. Other devices were signed out.", "success")
    return RedirectResponse("/admin/profile", status_code=303)


# ------------------------------------------------------------------ users (admin)


@router.get("/users")
def list_users(request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    rows = db.execute(
        select(User, func.count(Post.id))
        .outerjoin(Post, Post.author_id == User.id)
        .group_by(User.id)
        .order_by(User.username)
    ).all()
    return admin_render(request, db, user, "admin/users.html", {"rows": rows})


@router.get("/users/new")
def new_user_form(request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    values = {"role": Role.AUTHOR, "is_active": True}
    return admin_render(request, db, user, "admin/user_form.html", {"target": None, "values": values, "errors": []})


def _active_admin_count(db: Session) -> int:
    return db.scalar(select(func.count(User.id)).where(User.role == Role.ADMIN, User.is_active.is_(True))) or 0


def _validate_user_form(db, target, username, email, display_name, role, password, is_active):
    """Return (errors, cleaned values)."""
    errors = []
    username = username.strip().lower()
    clean_email = normalize_email(email)
    name = " ".join(display_name.split())
    if target is None:
        if not USERNAME_RE.match(username):
            errors.append("Username: 3-40 characters, lowercase letters, digits, dot, dash or underscore.")
        elif db.scalar(select(User.id).where(User.username == username)):
            errors.append("That username is taken.")
    if not clean_email:
        errors.append("Enter a valid e-mail address.")
    else:
        stmt = select(User.id).where(User.email == clean_email)
        if target is not None:
            stmt = stmt.where(User.id != target.id)
        if db.scalar(stmt):
            errors.append("That e-mail address is already used.")
    if not name or len(name) > 80:
        errors.append("Enter a display name (80 characters at most).")
    if role not in Role.ALL:
        errors.append("Choose a role.")
    if target is None or password:
        problem = validate_password(password)
        if problem:
            errors.append(problem)
    losing_admin = target is not None and target.is_admin and target.is_active and (role != Role.ADMIN or not is_active)
    if losing_admin and _active_admin_count(db) <= 1:
        errors.append("This is the last active administrator, so it cannot be demoted or deactivated.")
    return errors, {"username": username, "email": clean_email, "display_name": name}


@router.post("/users/new", dependencies=[Depends(verify_csrf)])
def create_user(
    request: Request,
    username: str = Form(""),
    email: str = Form(""),
    display_name: str = Form(""),
    role: str = Form(Role.AUTHOR),
    password: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    errors, clean = _validate_user_form(db, None, username, email, display_name, role, password, True)
    if errors:
        values = {"username": username, "email": email, "display_name": display_name, "role": role, "is_active": True}
        return admin_render(
            request, db, user, "admin/user_form.html",
            {"target": None, "values": values, "errors": errors}, status_code=422,
        )  # fmt: skip
    db.add(User(**clean, role=role, password_hash=hash_password(password)))
    db.commit()
    flash(request, f"User “{clean['username']}” created.", "success")
    return RedirectResponse("/admin/users", status_code=303)


@router.get("/users/{user_id}")
def edit_user_form(user_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found.")
    values = {
        "username": target.username, "email": target.email, "display_name": target.display_name,
        "role": target.role, "is_active": target.is_active,
    }  # fmt: skip
    return admin_render(request, db, user, "admin/user_form.html", {"target": target, "values": values, "errors": []})


@router.post("/users/{user_id}", dependencies=[Depends(verify_csrf)])
def update_user(
    user_id: int,
    request: Request,
    email: str = Form(""),
    display_name: str = Form(""),
    role: str = Form(Role.AUTHOR),
    password: str = Form(""),
    is_active: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(404, "User not found.")
    active = is_active == "on"
    errors, clean = _validate_user_form(db, target, target.username, email, display_name, role, password, active)
    if errors:
        values = {
            "username": target.username,
            "email": email,
            "display_name": display_name,
            "role": role,
            "is_active": active,
        }
        return admin_render(
            request, db, user, "admin/user_form.html",
            {"target": target, "values": values, "errors": errors}, status_code=422,
        )  # fmt: skip
    target.email, target.display_name, target.role, target.is_active = (
        clean["email"],
        clean["display_name"],
        role,
        active,
    )
    if password:
        target.password_hash = hash_password(password)  # signs that user out everywhere
        if target.id == user.id:
            request.session["pv"] = password_fingerprint(target.password_hash)
    db.commit()
    flash(request, "User saved.", "success")
    return RedirectResponse("/admin/users", status_code=303)


# ------------------------------------------------------------------ subscribers (admin)


@router.get("/subscribers")
def list_subscribers(
    request: Request, page: int = 1, db: Session = Depends(get_db), user: User = Depends(require_admin)
):
    stmt = select(Subscriber).order_by(Subscriber.created_at.desc(), Subscriber.id.desc())
    subscribers, pager = paginate(db, stmt, select(func.count(Subscriber.id)), page, 25)
    confirmed = db.scalar(select(func.count(Subscriber.id)).where(Subscriber.confirmed.is_(True)))
    deliveries = dict(db.execute(select(Delivery.status, func.count(Delivery.id)).group_by(Delivery.status)).all())
    return admin_render(
        request, db, user, "admin/subscribers.html",
        {"subscribers": subscribers, "pager": pager, "confirmed": confirmed, "deliveries": deliveries},
    )  # fmt: skip


@router.post("/subscribers/retry-failed", dependencies=[Depends(verify_csrf)])
def retry_failed_emails(
    request: Request,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    """Give e-mails that failed for good another round of attempts."""
    count = requeue_failed(db)
    if count:
        background.add_task(run_scheduled_tasks)
        flash(request, f"{count} failed e-mail(s) were queued to be sent again.", "success")
    else:
        flash(request, "There are no failed e-mails to retry.", "info")
    return RedirectResponse("/admin/subscribers", status_code=303)


def _csv_safe(value: str) -> str:
    """Stop spreadsheet formula injection (a cell starting with = + - @ would be executed)."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


@router.get("/subscribers.csv")
def export_subscribers(db: Session = Depends(get_db), user: User = Depends(require_admin)):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["email", "confirmed", "subscribed_at"])
    for s in db.scalars(select(Subscriber).order_by(Subscriber.created_at)):
        writer.writerow([_csv_safe(s.email), "yes" if s.confirmed else "no", s.created_at.isoformat()])
    return Response(
        out.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="subscribers.csv"'},
    )


@router.post("/subscribers/{subscriber_id}/delete", dependencies=[Depends(verify_csrf)])
def delete_subscriber(
    subscriber_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)
):
    subscriber = db.get(Subscriber, subscriber_id)
    if subscriber is None:
        raise HTTPException(404, "Subscriber not found.")
    db.delete(subscriber)
    db.commit()
    flash(request, "Subscriber removed.", "success")
    return RedirectResponse("/admin/subscribers", status_code=303)


# ------------------------------------------------------------------ image upload (for the editor)

IMAGE_TYPES = [
    (b"\x89PNG\r\n\x1a\n", ".png"),
    (b"\xff\xd8\xff", ".jpg"),
    (b"GIF87a", ".gif"),
    (b"GIF89a", ".gif"),
]


def detect_image_extension(data: bytes) -> str | None:
    """Decide the file type from the content itself, never from the client's file name."""
    for magic, extension in IMAGE_TYPES:
        if data.startswith(magic):
            return extension
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


@router.post("/upload", dependencies=[Depends(verify_csrf)])
async def upload_image(upload: UploadFile = File(...), user: User = Depends(require_user)):
    settings = get_settings()
    limit = settings.max_upload_mb * 1024 * 1024
    data = await upload.read(limit + 1)
    if len(data) > limit:
        return JSONResponse({"error": {"message": f"The image is larger than {settings.max_upload_mb} MB."}}, 413)
    extension = detect_image_extension(data)
    if extension is None:
        return JSONResponse({"error": {"message": "Only PNG, JPEG, GIF and WebP images are allowed."}}, 415)
    folder = Path(settings.upload_dir)
    folder.mkdir(parents=True, exist_ok=True)
    name = f"{secrets.token_hex(12)}{extension}"
    (folder / name).write_bytes(data)
    return {"url": f"/uploads/{name}"}
