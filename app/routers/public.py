"""The public site: post lists, post pages, author / category / tag pages, comments."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.config import get_settings
from app.database import get_db
from app.deps import get_current_user
from app.models import Category, Comment, CommentStatus, Post, Tag, User, live_clause
from app.ratelimit import limiter
from app.security import verify_csrf
from app.utils import client_ip, escape_like, normalize_email, paginate, utcnow
from app.web import flash, public_render

router = APIRouter()

POST_OPTIONS = (selectinload(Post.tags), joinedload(Post.author), joinedload(Post.category))


def live_posts_page(db: Session, extra: list, page: int):
    conditions = [live_clause(utcnow()), *extra]
    stmt = select(Post).options(*POST_OPTIONS).where(*conditions).order_by(Post.publish_at.desc(), Post.id.desc())
    count_stmt = select(func.count(Post.id)).where(*conditions)
    return paginate(db, stmt, count_stmt, page, get_settings().posts_per_page)


def list_page(request: Request, db: Session, page: int, extra: list, path: str, **context):
    posts, pager = live_posts_page(db, extra, page)
    return public_render(request, db, "list.html", {"posts": posts, "pager": pager, "list_path": path, **context})


@router.get("/")
def home(request: Request, page: int = 1, q: str = "", db: Session = Depends(get_db)):
    q = q.strip()[:100]
    extra = []
    if q:
        like = f"%{escape_like(q)}%"
        extra.append(
            Post.title.ilike(like, escape="\\")
            | Post.excerpt.ilike(like, escape="\\")
            | Post.body.ilike(like, escape="\\")
        )
    return list_page(request, db, page, extra, "/", q=q, heading=None, intro=None)


@router.get("/category/{slug}")
def category_page(slug: str, request: Request, page: int = 1, db: Session = Depends(get_db)):
    category = db.scalar(select(Category).where(Category.slug == slug))
    if category is None:
        raise HTTPException(404, "That category does not exist.")
    return list_page(
        request, db, page, [Post.category_id == category.id], f"/category/{slug}", q="",
        heading=f"Category: {category.name}", intro=category.description,
    )  # fmt: skip


@router.get("/tag/{slug}")
def tag_page(slug: str, request: Request, page: int = 1, db: Session = Depends(get_db)):
    tag = db.scalar(select(Tag).where(Tag.slug == slug))
    if tag is None:
        raise HTTPException(404, "That tag does not exist.")
    return list_page(
        request, db, page, [Post.tags.any(Tag.id == tag.id)], f"/tag/{slug}", q="",
        heading=f"Tagged: {tag.name}", intro=None,
    )  # fmt: skip


@router.get("/author/{username}")
def author_page(username: str, request: Request, page: int = 1, db: Session = Depends(get_db)):
    author = db.scalar(select(User).where(User.username == username.lower(), User.is_active.is_(True)))
    if author is None:
        raise HTTPException(404, "That author does not exist.")
    posts, pager = live_posts_page(db, [Post.author_id == author.id], page)
    return public_render(
        request, db, "author.html",
        {"author": author, "posts": posts, "pager": pager, "list_path": f"/author/{username}", "q": ""},
    )  # fmt: skip


def render_post(request, db, post, *, errors=None, values=None, status_code=200):
    comments = db.scalars(
        select(Comment)
        .where(Comment.post_id == post.id, Comment.status == CommentStatus.APPROVED)
        .order_by(Comment.created_at, Comment.id)
    ).all()
    related = []
    if post.category_id:
        related = db.scalars(
            select(Post)
            .options(*POST_OPTIONS)
            .where(live_clause(utcnow()), Post.category_id == post.category_id, Post.id != post.id)
            .order_by(Post.publish_at.desc())
            .limit(3)
        ).all()
    return public_render(
        request, db, "post.html",
        {
            "post": post, "comments": comments, "related": related, "preview": False,
            "form_errors": errors or [], "form_values": values or {},
        },
        status_code,
    )  # fmt: skip


def get_live_post(db: Session, slug: str) -> Post:
    post = db.scalar(select(Post).options(*POST_OPTIONS).where(Post.slug == slug, live_clause(utcnow())))
    if post is None:
        raise HTTPException(404, "That post does not exist (or is not published yet).")
    return post


@router.get("/post/{slug}")
def post_page(slug: str, request: Request, db: Session = Depends(get_db)):
    return render_post(request, db, get_live_post(db, slug))


@router.post("/post/{slug}/comment", dependencies=[Depends(verify_csrf)])
def add_comment(
    slug: str,
    request: Request,
    name: str = Form(""),
    email: str = Form(""),
    body: str = Form(""),
    website: str = Form(""),  # honeypot: real visitors never see or fill this field
    db: Session = Depends(get_db),
    user: User | None = Depends(get_current_user),
):
    settings = get_settings()
    post = get_live_post(db, slug)
    target = f"/post/{post.slug}#comments"

    if website.strip():  # a bot: say thanks, store nothing
        flash(request, "Thanks! Your comment is waiting for moderation.", "success")
        return RedirectResponse(target, status_code=303)

    name = " ".join(name.split())
    clean_email = normalize_email(email)
    body = body.strip()
    errors = []
    if not name or len(name) > 80:
        errors.append("Please enter your name (80 characters at most).")
    if not clean_email:
        errors.append("Please enter a valid e-mail address (it is never shown).")
    if len(body) < 2:
        errors.append("Please write a comment.")
    elif len(body) > 2000:
        errors.append("Comments can be at most 2000 characters.")
    if errors:
        values = {"name": name, "email": email, "body": body}
        return render_post(request, db, post, errors=errors, values=values, status_code=422)

    if not limiter.allow(f"comment:{client_ip(request)}", settings.comment_rate_limit, 600):
        values = {"name": name, "email": email, "body": body}
        return render_post(
            request, db, post, errors=["You are commenting too fast. Please wait a few minutes."],
            values=values, status_code=429,
        )  # fmt: skip

    approved = user is not None and user.is_admin  # the site owner does not moderate themselves
    db.add(
        Comment(
            post_id=post.id,
            name=name,
            email=clean_email,
            body=body,
            status=CommentStatus.APPROVED if approved else CommentStatus.PENDING,
        )
    )
    db.commit()
    flash(
        request,
        "Your comment was published." if approved else "Thanks! Your comment is waiting for moderation.",
        "success",
    )
    return RedirectResponse(target, status_code=303)
