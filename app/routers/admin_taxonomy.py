"""Categories and tags (administrators only)."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.deps import require_admin
from app.models import Category, Tag, User, post_tags
from app.security import verify_csrf
from app.utils import slugify, unique_slug
from app.web import admin_render, flash

router = APIRouter(prefix="/admin")


def _clean_name(name: str, limit: int) -> str | None:
    name = " ".join(name.split())
    return name if name and len(name) <= limit else None


# ------------------------------------------------------------------ categories


@router.get("/categories")
def list_categories(request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    from app.models import Post

    rows = db.execute(
        select(Category, func.count(Post.id))
        .outerjoin(Post, Post.category_id == Category.id)
        .group_by(Category.id)
        .order_by(Category.name)
    ).all()
    return admin_render(request, db, user, "admin/taxonomy.html", {"kind": "category", "rows": rows})


@router.post("/categories", dependencies=[Depends(verify_csrf)])
def create_category(
    request: Request,
    name: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    clean = _clean_name(name, 60)
    if not clean:
        flash(request, "Enter a category name (60 characters at most).", "error")
    elif db.scalar(select(Category.id).where(func.lower(Category.name) == clean.lower())):
        flash(request, "A category with that name already exists.", "error")
    else:
        db.add(
            Category(
                name=clean,
                slug=unique_slug(db, Category, slugify(clean, fallback="category")),
                description=description.strip()[:300],
            )
        )
        db.commit()
        flash(request, f"Category “{clean}” added.", "success")
    return RedirectResponse("/admin/categories", status_code=303)


@router.post("/categories/{category_id}", dependencies=[Depends(verify_csrf)])
def update_category(
    category_id: int,
    request: Request,
    name: str = Form(""),
    description: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(404, "Category not found.")
    clean = _clean_name(name, 60)
    clash = clean and db.scalar(
        select(Category.id).where(func.lower(Category.name) == clean.lower(), Category.id != category.id)
    )
    if not clean or clash:
        flash(request, "That name is empty, too long or already used.", "error")
    else:
        category.name = clean
        category.description = description.strip()[:300]
        db.commit()
        flash(request, "Category saved.", "success")
    return RedirectResponse("/admin/categories", status_code=303)


@router.post("/categories/{category_id}/delete", dependencies=[Depends(verify_csrf)])
def delete_category(
    category_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)
):
    category = db.get(Category, category_id)
    if category is None:
        raise HTTPException(404, "Category not found.")
    db.delete(category)  # posts keep existing, they just lose the category
    db.commit()
    flash(request, "Category deleted. Its posts are now uncategorised.", "success")
    return RedirectResponse("/admin/categories", status_code=303)


# ------------------------------------------------------------------ tags


@router.get("/tags")
def list_tags(request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    rows = db.execute(
        select(Tag, func.count(post_tags.c.post_id))
        .outerjoin(post_tags, post_tags.c.tag_id == Tag.id)
        .group_by(Tag.id)
        .order_by(Tag.name)
    ).all()
    return admin_render(request, db, user, "admin/taxonomy.html", {"kind": "tag", "rows": rows})


@router.post("/tags/{tag_id}", dependencies=[Depends(verify_csrf)])
def rename_tag(
    tag_id: int,
    request: Request,
    name: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    tag = db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(404, "Tag not found.")
    clean = _clean_name(name, 40)
    new_slug = slugify(clean or "", fallback="")
    clash = new_slug and db.scalar(select(Tag.id).where(Tag.slug == new_slug, Tag.id != tag.id))
    if not clean or not new_slug or clash:
        flash(request, "That name is empty, too long or already used by another tag.", "error")
    else:
        tag.name, tag.slug = clean, new_slug
        try:
            db.commit()
            flash(request, "Tag saved.", "success")
        except IntegrityError:
            db.rollback()
            flash(request, "Another tag already uses that name.", "error")
    return RedirectResponse("/admin/tags", status_code=303)


@router.post("/tags/{tag_id}/delete", dependencies=[Depends(verify_csrf)])
def delete_tag(tag_id: int, request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    tag = db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(404, "Tag not found.")
    db.delete(tag)
    db.commit()
    flash(request, "Tag deleted.", "success")
    return RedirectResponse("/admin/tags", status_code=303)
