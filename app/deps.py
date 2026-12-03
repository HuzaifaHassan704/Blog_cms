"""FastAPI dependencies: database session, current user, role checks."""

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.security import password_fingerprint


class LoginRequired(Exception):
    """Raised for anonymous visitors on admin pages; turned into a redirect to the login page."""

    def __init__(self, next_url: str):
        self.next_url = next_url


def get_current_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    user_id = request.session.get("uid")
    if not user_id:
        return None
    user = db.get(User, user_id)
    valid = (
        user is not None and user.is_active and request.session.get("pv") == password_fingerprint(user.password_hash)
    )
    if not valid:  # deactivated, deleted, or the password was changed elsewhere
        request.session.clear()
        return None
    return user


def require_user(request: Request, user: User | None = Depends(get_current_user)) -> User:
    if user is None:
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise LoginRequired(target)
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if not user.is_admin:
        raise HTTPException(403, "Only administrators can do that.")
    return user


__all__ = ["LoginRequired", "get_current_user", "require_admin", "require_user"]
