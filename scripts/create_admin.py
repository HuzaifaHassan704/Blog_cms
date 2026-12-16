"""Create (or reset) an administrator account.

python -m scripts.create_admin you@example.com "Your Name" "<a strong password>" [username]
"""

import sys

from sqlalchemy import select

from app.database import SessionLocal
from app.models import Role, User
from app.security import hash_password, validate_password
from app.utils import normalize_email, slugify


def create_admin(email: str, display_name: str, password: str, username: str | None = None) -> User:
    address = normalize_email(email)
    if not address:
        raise SystemExit(f"'{email}' is not a valid e-mail address.")
    problem = validate_password(password)
    if problem:
        raise SystemExit(problem)
    with SessionLocal() as db:
        user = db.scalar(select(User).where(User.email == address))
        if user is None:
            name = (username or slugify(address.split("@")[0], fallback="admin")).lower()
            user = User(username=name, email=address, display_name=display_name, password_hash="", role=Role.ADMIN)
            db.add(user)
        user.display_name, user.role, user.is_active = display_name, Role.ADMIN, True
        user.password_hash = hash_password(password)
        db.commit()
        return user


if __name__ == "__main__":
    if len(sys.argv) < 4:
        raise SystemExit(__doc__)
    created = create_admin(sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None)
    print(f"Administrator ready: username '{created.username}', e-mail {created.email}")
