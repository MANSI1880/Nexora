"""Gemini credentials and request bounds shared by the chat model and the embeddings client."""
import os

from app.runtime import is_test_process, live_llm_tests_allowed

# Bound each Gemini call so outages and quota errors surface as a 503 quickly.
DEFAULT_GEMINI_TIMEOUT_SECONDS = 20.0
DEFAULT_GEMINI_MAX_RETRIES = 1


def get_gemini_api_key() -> str | None:
    """The configured key, or None.

    A test process never gets the key unless RUN_LIVE_LLM_TESTS=1, so tests cannot reach
    Gemini by accident even if .env or the shell provides a real key.
    """
    if is_test_process() and not live_llm_tests_allowed():
        return None
    return os.environ.get("GEMINI_API_KEY") or None


def gemini_timeout_seconds() -> float:
    return float(os.environ.get("GEMINI_TIMEOUT_SECONDS", DEFAULT_GEMINI_TIMEOUT_SECONDS))


def gemini_max_retries() -> int:
    return int(os.environ.get("GEMINI_MAX_RETRIES", DEFAULT_GEMINI_MAX_RETRIES))
