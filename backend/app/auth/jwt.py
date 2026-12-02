import os
from datetime import datetime, timedelta, timezone
from jose import jwt

DEFAULT_JWT_ALGORITHM = "HS256"
# Only HMAC algorithms are accepted: the app signs with a shared secret, and anything else
# (e.g. "none" or an asymmetric algorithm fed a secret) must never be configurable.
ALLOWED_JWT_ALGORITHMS = {"HS256", "HS384", "HS512"}
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", DEFAULT_JWT_ALGORITHM)
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "30"))

# JWT_SECRET must be configured explicitly in every environment, development included:
# there is no fallback, because any secret written in this repo is public.
MIN_JWT_SECRET_LENGTH = 32
MIN_JWT_SECRET_DISTINCT_CHARS = 10
KNOWN_DEFAULT_SECRETS = {
    "change-me", "secret", "dev-jwt-secret-not-for-prod", "nexora-insecure-development-only-jwt-secret",
}
# Fragments of placeholder text (e.g. from .env.example) that must never be used as a real secret.
PLACEHOLDER_MARKERS = (
    "change-me", "changeme", "change_me", "replace", "placeholder", "example",
    "your-secret", "your_secret", "not-for-prod", "insecure",
)

def validate_jwt_secret(secret: str | None = None) -> bool:
    """Raises ValueError unless the secret (default: JWT_SECRET) is explicitly set and strong.

    Never includes the secret in the error.
    """
    sec = secret if secret is not None else os.getenv("JWT_SECRET", "")
    problem = None
    if not sec:
        problem = "is not set"
    elif sec.lower() in KNOWN_DEFAULT_SECRETS or any(m in sec.lower() for m in PLACEHOLDER_MARKERS):
        problem = "is a known default or placeholder value"
    elif len(sec) < MIN_JWT_SECRET_LENGTH:
        problem = f"is shorter than {MIN_JWT_SECRET_LENGTH} characters"
    elif len(set(sec)) < MIN_JWT_SECRET_DISTINCT_CHARS:
        problem = "is too repetitive to be random"
    if problem:
        raise ValueError(
            f"JWT_SECRET {problem}. Generate one with "
            "`python -c \"import secrets; print(secrets.token_urlsafe(48))\"` and set it in the environment or .env."
        )
    return True

def get_jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET", "")
    validate_jwt_secret(secret)
    return secret

def get_jwt_algorithm() -> str:
    algorithm = os.getenv("JWT_ALGORITHM", DEFAULT_JWT_ALGORITHM).strip()
    if algorithm not in ALLOWED_JWT_ALGORITHMS:
        raise ValueError(
            f"JWT_ALGORITHM must be one of {sorted(ALLOWED_JWT_ALGORITHMS)}; got an unsupported value."
        )
    return algorithm

def validate_jwt_config() -> None:
    """Startup check: a strong secret and an allowed algorithm."""
    validate_jwt_secret()
    get_jwt_algorithm()

def create_access_token(data: dict, expires_delta: timedelta | None = None) -> str:
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.now(timezone.utc) + expires_delta
    else:
        expire = datetime.now(timezone.utc) + timedelta(minutes=JWT_EXPIRE_MINUTES)

    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, get_jwt_secret(), algorithm=get_jwt_algorithm())
    return encoded_jwt
