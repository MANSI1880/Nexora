import asyncio
import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, status
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.auth import router as auth_router
from app.api.tickets import router as tickets_router
from app.api.chat import router as chat_router
from app.api.kb import router as kb_router
from app.auth.jwt import validate_jwt_config
from app.database.connection import AsyncSessionLocal
from app.runtime import is_test_process
from app.security.client_ip import trusted_proxies
from app.security.rate_limit import RateLimitExceeded, RateLimiterUnavailable, validate_rate_limit_config
from app.security.request_limits import RequestBodyLimitMiddleware

logger = logging.getLogger(__name__)
DEFAULT_CORS_ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000"]

def _normalize_cors_origin(origin: str) -> str:
    cleaned = origin.strip().rstrip("/")
    if not cleaned:
        return ""
    if cleaned.lower().startswith(("http://", "https://")):
        return cleaned
    return f"https://{cleaned}"

def get_cors_origins(cors_env: str | None = None) -> list[str]:
    raw = cors_env if cors_env is not None else os.getenv("CORS_ORIGINS")
    if not raw:
        return DEFAULT_CORS_ORIGINS.copy()
    origins = []
    for origin in raw.split(","):
        token = origin.strip()
        if not token or token == "*":
            continue
        normalized = _normalize_cors_origin(token)
        if normalized:
            origins.append(normalized)
    return origins if origins else DEFAULT_CORS_ORIGINS.copy()

DEFAULT_PROD_CORS_ORIGIN_REGEX = (
    r"^https://([a-z0-9-]+\.vercel\.app|nexora-frontend(-[a-z0-9]+)?\.onrender\.com)$"
)

def get_cors_origin_regex(
    regex_env: str | None = None,
    environment: str | None = None,
) -> str | None:
    raw = regex_env if regex_env is not None else os.getenv("CORS_ORIGIN_REGEX")
    cleaned = (raw or "").strip()
    if cleaned:
        return cleaned
    env_name = (environment if environment is not None else os.getenv("ENVIRONMENT", "")).strip().lower()
    if env_name == "production":
        return DEFAULT_PROD_CORS_ORIGIN_REGEX
    return None

async def _warmup_db() -> None:
    if is_test_process():
        return
    try:
        async with AsyncSessionLocal() as session:
            await asyncio.wait_for(session.execute(text("SELECT 1")), timeout=5.0)
    except Exception as exc:
        logger.warning("Startup DB warmup skipped: %s", type(exc).__name__)


async def _warmup_vector_store() -> None:
    try:
        from app.rag.retriever import get_vector_store
        await asyncio.to_thread(get_vector_store)
    except Exception as exc:
        logger.warning("Startup vector store warmup skipped: %s", type(exc).__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    import sys
    if sys.platform == "win32":
        import socket
        try:
            loop = asyncio.get_running_loop()
            orig = loop.getaddrinfo
            async def ipv4_first(host, port, *args, **kwargs):
                res = await orig(host, port, *args, **kwargs)
                return sorted(res, key=lambda x: 0 if x[0] == socket.AF_INET else 1)
            loop.getaddrinfo = ipv4_first
        except RuntimeError:
            pass

    validate_jwt_config()
    validate_rate_limit_config()
    trusted_proxies()  # a malformed TRUSTED_PROXIES fails startup instead of every request
    await asyncio.gather(_warmup_db(), _warmup_vector_store(), return_exceptions=True)
    yield

app = FastAPI(title="Nexora API", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=get_cors_origins(),
    allow_origin_regex=get_cors_origin_regex(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(RequestBodyLimitMiddleware)

@app.exception_handler(RateLimitExceeded)
async def rate_limit_exceeded_handler(request, exc: RateLimitExceeded):
    return JSONResponse(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        content={"detail": exc.response_detail()},
        headers={"Retry-After": str(exc.retry_after)},
    )

@app.exception_handler(RateLimiterUnavailable)
async def rate_limiter_unavailable_handler(request, exc: RateLimiterUnavailable):
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": {"code": "RATE_LIMITER_UNAVAILABLE", "message": "The service is temporarily unavailable. Please try again shortly."}},
    )

app.include_router(auth_router)
app.include_router(tickets_router)
app.include_router(chat_router)
app.include_router(kb_router)

@app.get("/")
def read_root():
    return {"message": "Welcome to Nexora API"}

@app.get("/health")
async def health_check():
    try:
        async with AsyncSessionLocal() as session:
            await session.execute(text("SELECT 1"))
        return {"status": "healthy", "database": "connected"}
    except Exception:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={"status": "unhealthy", "database": "disconnected"}
        )
