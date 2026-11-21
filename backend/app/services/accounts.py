from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select

from app.auth.security import hash_password_async, verify_password_async
from app.models.user import User
from app.schemas.user import UserCreate
from app.services.audit import record_audit, safe_for_log

class RegistrationConflict(Exception):
    """The username or email is already taken. Deliberately does not say which."""

async def register_user(db: AsyncSession, user_in: UserCreate) -> User:
    """Creates the user and its audit entry in one transaction."""
    taken = await db.execute(
        select(User.id).where(or_(User.username == user_in.username, User.email == user_in.email))
    )
    if taken.first() is not None:
        raise RegistrationConflict()

    new_user = User(
        username=user_in.username,
        email=user_in.email,
        hashed_password=await hash_password_async(user_in.password),
        role="user",
        is_active=True,
    )
    db.add(new_user)
    try:
        await db.flush()
        record_audit(db, "registration", user_id=new_user.id, details=f"User {new_user.username} registered.")
        await db.commit()
    except IntegrityError:
        # Lost a race with a concurrent registration for the same username/email.
        await db.rollback()
        raise RegistrationConflict() from None
    except Exception:
        await db.rollback()
        raise
    await db.refresh(new_user)
    return new_user

async def authenticate(db: AsyncSession, username: str, password: str) -> tuple[User | None, bool]:
    """(matching user or None, credentials valid). Unknown usernames cost the same bcrypt time as real ones."""
    clean_username = username.strip()
    result = await db.execute(
        select(User).where(or_(User.username == clean_username, User.email == clean_username))
    )
    user = result.scalars().first()
    valid = await verify_password_async(password, user.hashed_password if user else None)
    return user, user is not None and valid

async def record_login(db: AsyncSession, username: str, user: User | None, success: bool) -> None:
    if success:
        record_audit(db, "successful_login", user_id=user.id, details=f"User {user.username} logged in.")
    else:
        record_audit(
            db, "failed_login", user_id=user.id if user else None,
            details=f"Failed login attempt for username {safe_for_log(username)}",
        )
    await db.commit()
