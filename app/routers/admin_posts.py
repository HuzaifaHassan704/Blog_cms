"""Post management: list, create, edit, publish / schedule, delete, preview."""

from dataclasses import dataclass

from fastapi import APIRouter, BackgroundTasks, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.database import get_db
from app.deps import require_user
from app.models import Category, Comment, CommentStatus, Post, PostStatus, Tag, User
from app.notifications import run_scheduled_tasks
from app.security import html_to_text, sanitize_html, verify_csrf
from app.utils import escape_like, paginate, parse_local_datetime, slugify, unique_slug, utcnow
from app.web import admin_render, flash, public_render

router = APIRouter(prefix="/admin/posts")

ACTIONS = ("draft", "publish", "schedule")
MAX_BODY = 200_000
MAX_TAGS = 10


@dataclass
class PostForm:
    title: str = ""
    slug: str = ""
    excerpt: str = ""
    body: str = ""
    category_id: str = ""
    tags: str = ""
    action: str = "draft"
    publish_at: str = ""
    tz_offset: str = ""


def post_form(
    title: str = Form(""),
    slug: str = Form(""),
    excerpt: str = Form(""),
    body: str = Form(""),
    category_id: str = Form(""),
    tags: str = Form(""),
    action: str = Form("draft"),
    publish_at: str = Form(""),
    tz_offset: str = Form(""),
) -> PostForm:
    return PostForm(title, slug, excerpt, body, category_id, tags, action, publish_at, tz_offset)


def get_post_or_404(db: Session, post_id: int, user: User) -> Post:
    """Authors may only touch their own posts; admins may touch all. Others get a 404."""
    post = db.get(Post, post_id)
    if post is None or (not user.is_admin and post.author_id != user.id):
        raise HTTPException(404, "Post not found.")
    return post


def parse_tags(raw: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for part in raw.split(","):
        name = " ".join(part.split())
        key = slugify(name, fallback="")
        if name and key and key not in seen:
            seen.add(key)
            names.append(name)
    return names


def apply_status(post: Post, action: str, publish_at=None) -> None:
    """Move a post to draft / published / scheduled. Keeps an old publish date when re-publishing."""
    now = utcnow()
    if action == "publish":
        post.status = PostStatus.PUBLISHED
        if post.publish_at is None or post.publish_at > now:
            post.publish_at = now
    elif action == "schedule":
        post.status = PostStatus.SCHEDULED
        post.publish_at = publish_at
    else:
        post.status = PostStatus.DRAFT


def form_context(db: Session, post: Post | None, form: PostForm, errors: list[str]) -> dict:
    return {
        "post": post,
        "form": form,
        "errors": errors,
        "categories": db.scalars(select(Category).order_by(Category.name)).all(),
    }


def form_from_post(post: Post) -> PostForm:
    return PostForm(
        title=post.title,
        slug=post.slug,
        excerpt=post.excerpt,
        body=post.body,
        category_id=str(post.category_id or ""),
        tags=", ".join(t.name for t in post.tags),
        action="draft",
        publish_at=post.publish_at.strftime("%Y-%m-%dT%H:%M") if post.publish_at else "",
    )


@router.get("")
def list_posts(
    request: Request,
    status: str = "",
    q: str = "",
    page: int = 1,
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    conditions = []
    if not user.is_admin:
        conditions.append(Post.author_id == user.id)
    if status in PostStatus.ALL:
        conditions.append(Post.status == status)
    q = q.strip()[:100]
    if q:
        conditions.append(Post.title.ilike(f"%{escape_like(q)}%", escape="\\"))
    stmt = (
        select(Post)
        .options(joinedload(Post.author), joinedload(Post.category))
        .where(*conditions)
        .order_by(Post.updated_at.desc(), Post.id.desc())
    )
    count_stmt = select(func.count(Post.id)).where(*conditions)
    posts, pager = paginate(db, stmt, count_stmt, page, 15)
    pending = {}
    if user.is_admin and posts:
        rows = db.execute(
            select(Comment.post_id, func.count(Comment.id))
            .where(Comment.status == CommentStatus.PENDING, Comment.post_id.in_([p.id for p in posts]))
            .group_by(Comment.post_id)
        ).all()
        pending = dict(rows)
    return admin_render(
        request, db, user, "admin/posts.html",
        {"posts": posts, "pager": pager, "status": status, "q": q, "pending_by_post": pending},
    )  # fmt: skip


@router.get("/new")
def new_post_form(request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    return admin_render(request, db, user, "admin/post_form.html", form_context(db, None, PostForm(), []))


def save_post(
    request: Request,
    background: BackgroundTasks,
    db: Session,
    user: User,
    post: Post | None,
    form: PostForm,
):
    errors: list[str] = []
    title = form.title.strip()
    action = form.action if form.action in ACTIONS else "draft"
    if not title:
        errors.append("Please give the post a title.")
    elif len(title) > 200:
        errors.append("The title can be at most 200 characters.")
    if len(form.body) > MAX_BODY:
        errors.append("The post is too long.")
    if len(form.excerpt) > 500:
        errors.append("The excerpt can be at most 500 characters.")
    if len(form.slug) > 100:
        errors.append("The URL slug can be at most 100 characters.")

    category = None
    if form.category_id.strip():
        category = db.get(Category, int(form.category_id)) if form.category_id.strip().isdigit() else None
        if category is None:
            errors.append("That category does not exist.")

    tag_names = parse_tags(form.tags)
    if len(tag_names) > MAX_TAGS:
        errors.append(f"Use at most {MAX_TAGS} tags.")
    if any(len(n) > 40 for n in tag_names):
        errors.append("A tag can be at most 40 characters.")

    now = utcnow()
    scheduled_for = None
    if action == "schedule":
        scheduled_for = parse_local_datetime(form.publish_at, form.tz_offset)
        if scheduled_for is None:
            errors.append("Choose a date and time to schedule the post.")
        elif scheduled_for <= now:
            errors.append("The scheduled time must be in the future.")
    clean_body = sanitize_html(form.body)
    if action in ("publish", "schedule") and not html_to_text(clean_body):
        errors.append("Write some content before publishing.")

    if errors:
        ctx = form_context(db, post, form, errors)
        return admin_render(request, db, user, "admin/post_form.html", ctx, status_code=422)

    with db.no_autoflush:  # the post is half-filled while we look up slugs and tags
        if post is None:
            post = Post(author_id=user.id)
        wanted = form.slug.strip()
        if wanted or not post.slug:
            post.slug = unique_slug(db, Post, slugify(wanted or title), exclude_id=post.id, max_len=100)
        post.title = title
        post.excerpt = form.excerpt.strip()
        post.body = clean_body
        post.category = category

        tags: list[Tag] = []
        for name in tag_names:
            slug = slugify(name, fallback="tag")
            tag = db.scalar(select(Tag).where(Tag.slug == slug))
            if tag is None:
                tag = Tag(name=name, slug=slug)
                db.add(tag)
            tags.append(tag)
        post.tags = tags

    apply_status(post, action, scheduled_for)
    db.add(post)
    db.commit()

    if action == "publish":
        background.add_task(run_scheduled_tasks)  # e-mails subscribers (once per post)
        flash(request, f"“{post.title}” is published.", "success")
        return RedirectResponse("/admin/posts", status_code=303)
    if action == "schedule":
        flash(request, f"“{post.title}” is scheduled.", "success")
        return RedirectResponse("/admin/posts", status_code=303)
    flash(request, "Draft saved.", "success")
    return RedirectResponse(f"/admin/posts/{post.id}/edit", status_code=303)


@router.post("/new", dependencies=[Depends(verify_csrf)])
def create_post(
    request: Request,
    background: BackgroundTasks,
    form: PostForm = Depends(post_form),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    return save_post(request, background, db, user, None, form)


@router.get("/{post_id}/edit")
def edit_post_form(post_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    post = get_post_or_404(db, post_id, user)
    return admin_render(request, db, user, "admin/post_form.html", form_context(db, post, form_from_post(post), []))


@router.post("/{post_id}/edit", dependencies=[Depends(verify_csrf)])
def update_post(
    post_id: int,
    request: Request,
    background: BackgroundTasks,
    form: PostForm = Depends(post_form),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    post = get_post_or_404(db, post_id, user)
    return save_post(request, background, db, user, post, form)


@router.post("/{post_id}/status", dependencies=[Depends(verify_csrf)])
def change_status(
    post_id: int,
    request: Request,
    background: BackgroundTasks,
    action: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    """Quick publish / unpublish from the post list."""
    post = get_post_or_404(db, post_id, user)
    if action not in ("publish", "draft"):
        raise HTTPException(400, "Unknown action.")
    if action == "publish" and not html_to_text(post.body):
        flash(request, "Write some content before publishing.", "error")
        return RedirectResponse("/admin/posts", status_code=303)
    apply_status(post, action)
    db.commit()
    if action == "publish":
        background.add_task(run_scheduled_tasks)
        flash(request, f"“{post.title}” is published.", "success")
    else:
        flash(request, f"“{post.title}” was moved back to drafts.", "success")
    return RedirectResponse("/admin/posts", status_code=303)


@router.post("/{post_id}/delete", dependencies=[Depends(verify_csrf)])
def delete_post(post_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    post = get_post_or_404(db, post_id, user)
    title = post.title
    db.delete(post)  # its comments go with it
    db.commit()
    flash(request, f"“{title}” was deleted.", "success")
    return RedirectResponse("/admin/posts", status_code=303)


@router.get("/{post_id}/preview")
def preview_post(post_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_user)):
    post = db.scalar(
        select(Post)
        .options(selectinload(Post.tags), joinedload(Post.author), joinedload(Post.category))
        .where(Post.id == post_id)
    )
    if post is None or (not user.is_admin and post.author_id != user.id):
        raise HTTPException(404, "Post not found.")
    return public_render(
        request, db, "post.html",
        {"post": post, "comments": [], "related": [], "preview": True, "form_error": None, "form_values": {}},
    )  # fmt: skip
