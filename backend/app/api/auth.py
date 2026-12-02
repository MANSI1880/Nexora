from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.connection import get_db
from app.schemas.user import UserCreate, UserResponse
from app.schemas.token import Token
from app.auth.jwt import create_access_token
from app.security.client_ip import get_client_ip
from app.security.rate_limit import RateLimiter, enforce, get_rate_limiter
from app.services import accounts

router = APIRouter(prefix="/api/auth", tags=["auth"])

REGISTRATION_CONFLICT_DETAIL = "Registration could not be completed with these details."

def normalize_username(username: str) -> str:
    return username.strip().lower()

@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(
    user_in: UserCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    limiter: RateLimiter = Depends(get_rate_limiter),
):
    await enforce(limiter, "register_ip", get_client_ip(request))
    try:
        return await accounts.register_user(db, user_in)
    except accounts.RegistrationConflict:
        # Same answer whether the username or the email is taken.
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=REGISTRATION_CONFLICT_DETAIL)

@router.post("/login", response_model=Token)
async def login(
    request: Request,
    form_data: OAuth2PasswordRequestForm = Depends(),
    db: AsyncSession = Depends(get_db),
    limiter: RateLimiter = Depends(get_rate_limiter),
):
    # Both limits are checked before any password hashing, and fail identically for real and unknown accounts.
    await enforce(limiter, "login_ip", get_client_ip(request))
    await enforce(limiter, "login_username", normalize_username(form_data.username))

    user, valid = await accounts.authenticate(db, form_data.username, form_data.password)
    if not valid:
        await accounts.record_login(db, form_data.username, user, success=False)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Only someone who knows the password learns that the account is disabled.
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Account is disabled")

    access_token = create_access_token(data={"sub": user.username, "role": user.role})
    await accounts.record_login(db, form_data.username, user, success=True)
    return {"access_token": access_token, "token_type": "bearer"}
