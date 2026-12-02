import asyncio
import os
import secrets
import threading
import weakref

import anyio
import anyio.to_thread
import bcrypt

# bcrypt only uses the first 72 bytes of a password; longer inputs are rejected, never truncated.
BCRYPT_MAX_PASSWORD_BYTES = 72
# bcrypt is deliberately slow (~250-350 ms). It runs in worker threads, capped so that a burst of
# logins cannot take every thread in the pool.
DEFAULT_BCRYPT_MAX_THREADS = 4

_dummy_hash: str | None = None
_dummy_lock = threading.Lock()
_limiters: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, anyio.CapacityLimiter]" = weakref.WeakKeyDictionary()

def hash_password(password: str) -> str:
    pwd_bytes = password.encode('utf-8')
    if len(pwd_bytes) > BCRYPT_MAX_PASSWORD_BYTES:
        raise ValueError(f"Password exceeds {BCRYPT_MAX_PASSWORD_BYTES} bytes")
    salt = bcrypt.gensalt()
    hashed_password = bcrypt.hashpw(password=pwd_bytes, salt=salt)
    return hashed_password.decode('utf-8')

def verify_password(plain_password: str, hashed_password: str) -> bool:
    password_byte_enc = plain_password.encode('utf-8')
    if len(password_byte_enc) > BCRYPT_MAX_PASSWORD_BYTES:
        # Spend the same time as a real check so the response time reveals nothing, then fail.
        bcrypt.checkpw(password_byte_enc[:BCRYPT_MAX_PASSWORD_BYTES], _get_dummy_hash().encode('utf-8'))
        return False
    hashed_password_byte_enc = hashed_password.encode('utf-8')
    return bcrypt.checkpw(password=password_byte_enc, hashed_password=hashed_password_byte_enc)

def _get_dummy_hash() -> str:
    """A hash of a random secret, used to make logins for unknown usernames cost the same as real ones."""
    global _dummy_hash
    if _dummy_hash is None:
        with _dummy_lock:
            if _dummy_hash is None:
                _dummy_hash = hash_password(secrets.token_urlsafe(32))
    return _dummy_hash

def _verify_or_dummy(plain_password: str, hashed_password: str | None) -> bool:
    if hashed_password is None:
        verify_password(plain_password, _get_dummy_hash())
        return False
    return verify_password(plain_password, hashed_password)

def _bcrypt_limiter() -> anyio.CapacityLimiter:
    loop = asyncio.get_running_loop()
    limiter = _limiters.get(loop)
    if limiter is None:
        limiter = anyio.CapacityLimiter(int(os.getenv("BCRYPT_MAX_THREADS", DEFAULT_BCRYPT_MAX_THREADS)))
        _limiters[loop] = limiter
    return limiter

async def hash_password_async(password: str) -> str:
    """hash_password off the event loop."""
    return await anyio.to_thread.run_sync(hash_password, password, limiter=_bcrypt_limiter())

async def verify_password_async(plain_password: str, hashed_password: str | None) -> bool:
    """verify_password off the event loop. hashed_password=None (unknown user) checks a dummy hash and fails."""
    return await anyio.to_thread.run_sync(_verify_or_dummy, plain_password, hashed_password, limiter=_bcrypt_limiter())
