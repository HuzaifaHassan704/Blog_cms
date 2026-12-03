"""Comment moderation queue (administrators only)."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.deps import require_admin
from app.models import Comment, CommentStatus, User
from app.security import verify_csrf
from app.utils import paginate, safe_next
from app.web import admin_render, flash

router = APIRouter(prefix="/admin/comments")

ACTIONS = {"approve": CommentStatus.APPROVED, "spam": CommentStatus.SPAM, "pending": CommentStatus.PENDING}


@router.get("")
def moderation_queue(
    request: Request,
    status: str = CommentStatus.PENDING,
    page: int = 1,
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    conditions = [] if status == "all" else [Comment.status == status]
    if status != "all" and status not in CommentStatus.ALL:
        status, conditions = CommentStatus.PENDING, [Comment.status == CommentStatus.PENDING]
    stmt = (
        select(Comment)
        .options(joinedload(Comment.post))
        .where(*conditions)
        .order_by(Comment.created_at.desc(), Comment.id.desc())
    )
    count_stmt = select(func.count(Comment.id)).where(*conditions)
    comments, pager = paginate(db, stmt, count_stmt, page, 20)
    counts = dict(db.execute(select(Comment.status, func.count(Comment.id)).group_by(Comment.status)).all())
    return admin_render(
        request, db, user, "admin/comments.html",
        {"comments": comments, "pager": pager, "status": status, "counts": counts},
    )  # fmt: skip


def _back(next_url: str) -> RedirectResponse:
    return RedirectResponse(safe_next(next_url, "/admin/comments"), status_code=303)


@router.post("/bulk", dependencies=[Depends(verify_csrf)])
async def bulk_action(request: Request, db: Session = Depends(get_db), user: User = Depends(require_admin)):
    form = await request.form()
    action = str(form.get("action", ""))
    ids = [int(v) for v in form.getlist("ids") if str(v).isdigit()]
    next_url = str(form.get("next", ""))
    if action not in (*ACTIONS, "delete"):
        flash(request, "Choose an action.", "error")
    elif not ids:
        flash(request, "Select at least one comment.", "error")
    elif action == "delete":
        db.execute(delete(Comment).where(Comment.id.in_(ids)))
        db.commit()
        flash(request, f"Deleted {len(ids)} comment(s).", "success")
    else:
        db.execute(update(Comment).where(Comment.id.in_(ids)).values(status=ACTIONS[action]))
        db.commit()
        flash(request, f"Updated {len(ids)} comment(s).", "success")
    return _back(next_url)


@router.post("/{comment_id}/{action}", dependencies=[Depends(verify_csrf)])
def single_action(
    comment_id: int,
    action: str,
    request: Request,
    next: str = Form(""),
    db: Session = Depends(get_db),
    user: User = Depends(require_admin),
):
    comment = db.get(Comment, comment_id)
    if comment is None or action not in (*ACTIONS, "delete"):
        raise HTTPException(404, "Comment not found.")
    if action == "delete":
        db.delete(comment)
        flash(request, "Comment deleted.", "success")
    else:
        comment.status = ACTIONS[action]
        flash(
            request,
            {"approve": "Comment approved.", "spam": "Marked as spam.", "pending": "Moved back to pending."}[action],
            "success",
        )
    db.commit()
    return _back(next)
