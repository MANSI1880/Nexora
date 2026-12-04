import re

from pydantic import BaseModel, EmailStr, field_validator
from typing import Optional

from app.auth.security import BCRYPT_MAX_PASSWORD_BYTES
from app.schemas.types import UtcDatetime

MIN_PASSWORD_LENGTH = 12
# 3-50 characters; letters, digits, dot, underscore, hyphen; must start with a letter or digit.
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,49}$")

class UserBase(BaseModel):
    username: str
    email: EmailStr

class UserCreate(UserBase):
    password: str

    @field_validator("username")
    @classmethod
    def validate_username(cls, value: str) -> str:
        if not USERNAME_PATTERN.fullmatch(value):
            raise ValueError(
                "User ID must be 3-50 characters, start with a letter or digit, and contain only "
                "letters, digits, '.', '_' or '-'"
            )
        return value

    @field_validator("email")
    @classmethod
    def validate_email_domain(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if not normalized.endswith("@gla.ac.in"):
            raise ValueError("Only official @gla.ac.in email addresses are allowed")
        return normalized

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Password must not be empty or only whitespace")
        if len(value) < MIN_PASSWORD_LENGTH:
            raise ValueError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters")
        if len(value.encode("utf-8")) > BCRYPT_MAX_PASSWORD_BYTES:
            raise ValueError(f"Password must be at most {BCRYPT_MAX_PASSWORD_BYTES} bytes (UTF-8)")
        return value

class UserResponse(UserBase):
    id: int
    role: str
    is_active: bool
    created_at: UtcDatetime

    model_config = {"from_attributes": True}
